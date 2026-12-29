# Copyright (c) 2026, Exacuer and contributors
# For license information, please see license.txt

import json
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, cint, flt, get_datetime, get_system_timezone, getdate, nowdate

# Patient and clinician details are not needed to supply the order, so they are never stored.
PRIVATE_KEYS = {
	"SurgeonName",
	"VisitNumber",
	"ConsignmentPatientReference",
	"ConsignmentDoctorReference",
}


class SurgicomOrder(Document):
	def process(self):
		"""Create the ERPNext document for this order. Failures are recorded on the order, not raised."""
		if self.reference_name:
			return

		handler = ORDER_TYPE_HANDLERS.get(self.order_type)
		if not handler:
			self.db_set({"status": "Not Supported", "error": None})
			return

		# Match again, in case masters were fixed since the order came in, and keep the result even on failure.
		self.match_masters()
		# Orders are written by the integration, not by users: every field is read only.
		self.save(ignore_permissions=True)

		frappe.db.savepoint("surgicom_order")
		try:
			reference = handler(self)
		except frappe.ValidationError as e:
			frappe.db.rollback(save_point="surgicom_order")
			self.reload()
			error = frappe.utils.strip_html(str(e).replace("<br>", "\n")) or _("Validation failed")
			self.db_set({"status": "Failed", "error": error})
			return
		except Exception:
			frappe.db.rollback(save_point="surgicom_order")
			self.reload()
			frappe.log_error(
				title=f"Surgicom order {self.name} failed",
				reference_doctype=self.doctype,
				reference_name=self.name,
			)
			self.db_set({"status": "Failed", "error": _("Unexpected error. See Error Log for details.")})
			return
		finally:
			frappe.clear_messages()

		self.db_set(
			{
				"status": "Imported",
				"error": None,
				"reference_doctype": reference.doctype,
				"reference_name": reference.name,
			}
		)

	@frappe.whitelist()
	def process_again(self) -> str:
		"""Retry after the masters were fixed."""
		frappe.only_for("System Manager")
		self.process()
		return self.status

	def match_masters(self):
		self.customer = find_customer(self.account)
		for row in self.items:
			row.item_code = find_item(row.product_code, row.nappi_code)


def save_order(data):
	"""Store an order as received. An order already stored is returned unchanged."""
	order_number = (data.get("OrderNumber") or "").strip()
	if not order_number:
		frappe.throw(_("Surgicom order has no OrderNumber"))
	if frappe.db.exists("Surgicom Order", order_number):
		return frappe.get_doc("Surgicom Order", order_number)

	order = frappe.get_doc(
		{
			"doctype": "Surgicom Order",
			"order_number": order_number,
			"order_type": (data.get("OrderType") or "").strip().upper(),
			"order_date": to_system_datetime(data.get("OrderCaptureDate")),
			"vendor_code": data.get("VendorCode"),
			"account": (data.get("Account") or "").strip(),
			"customer": find_customer(data.get("Account")),
			"hospital_name": data.get("HospitalName"),
			"ship_to_number": data.get("ShipToNumber"),
			"comments": data.get("Comments"),
			"extended_price": flt(data.get("ExtendedPrice")),
			"vat_total": flt(data.get("VatTotal")),
			"total": flt(data.get("Total")),
			"order_data": json.dumps(remove_private_details(data), indent=2),
			"items": [
				{
					"line_number": cint(line.get("LineNumber")),
					"product_code": (line.get("ProductCode") or "").strip(),
					"nappi_code": (line.get("NappiCode") or "").strip(),
					"stock_code": line.get("StockCode"),
					"item_description": (line.get("ItemDescription") or "")[:140],
					"item_code": find_item(line.get("ProductCode"), line.get("NappiCode")),
					"quantity": flt(line.get("Quantity")),
					"pack_size": flt(line.get("PackSize")),
					"loose_item": cint(line.get("LooseItem")),
					"unit_price": flt(line.get("UnitPrice")),
					"line_total": flt(line.get("LineTotal")),
				}
				for line in data.get("OrderDetails") or []
			],
		}
	)
	# Stored by the integration for the System Manager who fetched it; users cannot create orders.
	order.insert(ignore_permissions=True)
	return order


def to_system_datetime(value):
	"""Surgicom sends local times, sometimes with an offset such as +02:00. Store them in the site's time zone."""
	if not value:
		return None
	value = get_datetime(value)
	if value.tzinfo:
		value = value.astimezone(ZoneInfo(get_system_timezone())).replace(tzinfo=None)
	return value


def remove_private_details(value):
	if isinstance(value, dict):
		return {k: remove_private_details(v) for k, v in value.items() if k not in PRIVATE_KEYS}
	if isinstance(value, list):
		return [remove_private_details(v) for v in value]
	return value


def find_customer(account):
	account = (account or "").strip()
	return frappe.db.get_value("Customer", {"account_number": account, "disabled": 0}) if account else None


def find_item(product_code, nappi_code):
	"""Product Code is the Tshenolo item code. NAPPI is used only when it names exactly one item."""
	product_code = (product_code or "").strip()
	if product_code and frappe.db.exists("Item", {"name": product_code, "disabled": 0}):
		return product_code

	nappi_code = (nappi_code or "").strip()
	if nappi_code:
		items = frappe.get_all(
			"Item", filters={"nappi_code": nappi_code, "disabled": 0}, pluck="name", limit=2
		)
		if len(items) == 1:
			return items[0]


def check_masters(order):
	"""Stop with every missing master listed at once."""
	problems = []
	if not order.customer:
		problems.append(
			_("No Customer has Account Number {0} ({1})").format(order.account, order.hospital_name)
		)
	if not order.items:
		problems.append(_("Order has no lines"))
	for row in order.items:
		if not row.item_code:
			problems.append(
				_("Line {0}: no Item for Product Code {1} or NAPPI Code {2} ({3})").format(
					row.line_number, row.product_code, row.nappi_code, row.item_description
				)
			)
	if problems:
		frappe.throw("<br>".join(problems), title=_("Missing master data"))


def make_sales_order(order):
	check_masters(order)
	settings = frappe.get_cached_doc("Surgicom Settings")
	delivery_date = add_days(nowdate(), cint(settings.delivery_days))

	sales_order = frappe.get_doc(
		{
			"doctype": "Sales Order",
			"company": settings.company,
			"customer": order.customer,
			"transaction_date": nowdate(),
			"delivery_date": delivery_date,
			"po_no": order.order_number,
			"po_date": getdate(order.order_date) if order.order_date else None,
			"selling_price_list": settings.selling_price_list or None,
			"set_warehouse": settings.default_warehouse or None,
			"custom_surgicom_order": order.name,
			"items": [
				{
					"item_code": row.item_code,
					"qty": row.quantity,
					"rate": row.unit_price,
					"delivery_date": delivery_date,
					"warehouse": settings.default_warehouse or None,
					"custom_surgicom_line_number": row.line_number,
				}
				for row in order.items
			],
		}
	)
	# The caller is a System Manager or the integration's job; a Sales User role is not required.
	sales_order.flags.ignore_permissions = True
	sales_order.set_missing_values()
	# Keep the hospital's ordered price: pricing rules and price lists must not change it.
	for item, row in zip(sales_order.items, order.items, strict=True):
		item.price_list_rate = item.price_list_rate or row.unit_price
		item.discount_percentage = 0
		item.discount_amount = 0
		item.rate = row.unit_price
	sales_order.insert()
	return sales_order


ORDER_TYPE_HANDLERS = {
	"STANDARD": make_sales_order,
}


def import_order(data: dict):
	order = save_order(data)
	order.process()
	return order
