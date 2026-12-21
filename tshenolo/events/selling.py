from math import floor

import frappe
from frappe import _
from frappe.utils import flt, get_datetime, getdate, now_datetime

from tshenolo.tshenolo_selling.consignment import get_note_item_balance


def get_row_batches(row):
	batch_no, bundle = row.get("batch_no"), row.get("serial_and_batch_bundle")
	if not (batch_no or bundle) and row.docstatus == 1:
		# bundles created during submit are written to the database, not to the in-memory row
		batch_no, bundle = frappe.db.get_value(row.doctype, row.name, ["batch_no", "serial_and_batch_bundle"])
	if batch_no:
		return [batch_no]
	if bundle:
		return frappe.get_all(
			"Serial and Batch Entry",
			filters={"parent": bundle, "batch_no": ("is", "set")},
			pluck="batch_no",
			distinct=True,
		)
	return []


def set_supplier_lot_no(doc, method=None):
	for row in doc.items:
		batches = get_row_batches(row)
		lots = []
		if batches:
			lots = frappe.get_all(
				"Batch",
				filters={"name": ("in", batches), "supplier_lot_no": ("is", "set")},
				pluck="supplier_lot_no",
				distinct=True,
			)
		value = ", ".join(sorted(lots)) or None
		if value == row.get("supplier_lot_no"):
			continue
		if doc.docstatus == 1:
			row.db_set("supplier_lot_no", value, update_modified=False)
		else:
			row.supplier_lot_no = value


def copy_supplier_lot_to_batch(doc, method=None):
	for row in doc.items:
		if not row.get("supplier_lot_no"):
			continue
		for batch in get_row_batches(row):
			if not frappe.db.get_value("Batch", batch, "supplier_lot_no"):
				frappe.db.set_value("Batch", batch, "supplier_lot_no", row.supplier_lot_no)


def get_back_order_status(item, back_order_qty):
	if flt(item.qty) - flt(item.delivered_qty) <= 0:
		return 0, "Delivered"
	if flt(back_order_qty) > 0:
		return flt(back_order_qty), "Back Order"
	if flt(item.delivered_qty) > 0:
		return 0, "Partially Delivered"
	return 0, "Pending"


def get_stock_key(row):
	return row.item_code, row.warehouse or ""


def needs_stock(row):
	return bool(row.is_stock_item and not row.delivered_by_supplier and flt(row.qty) > flt(row.delivered_qty))


def get_open_order_lines(stock_keys, exclude_order=None):
	"""Undelivered stock lines of all submitted, active Sales Orders for the given (item, warehouse) pairs."""
	lines = frappe.db.sql(
		"""
		select soi.name, soi.parent, soi.idx, soi.item_code, soi.warehouse, soi.qty, soi.delivered_qty,
			soi.uom, soi.conversion_factor, soi.is_stock_item, soi.delivered_by_supplier,
			soi.back_order_qty, soi.line_status, so.transaction_date, so.creation
		from `tabSales Order Item` soi
		inner join `tabSales Order` so on so.name = soi.parent
		where so.docstatus = 1 and so.status not in ('Closed', 'Completed', 'On Hold')
			and soi.qty > soi.delivered_qty and soi.is_stock_item = 1 and soi.delivered_by_supplier = 0
			and soi.item_code in %(items)s and so.name != %(exclude_order)s
		""",
		{"items": list({item_code for item_code, _warehouse in stock_keys}), "exclude_order": exclude_order or ""},
		as_dict=True,
	)
	return [line for line in lines if get_stock_key(line) in stock_keys]


def allocate_stock(lines):
	"""Share the stock on hand between order lines, oldest order first.

	Returns {line name: {available_qty, back_order_qty}}, both in the UOM of the line.
	"""
	if not lines:
		return {}

	stock = {
		get_stock_key(d): max(flt(d.actual_qty), 0)
		for d in frappe.get_all(
			"Bin",
			filters={"item_code": ("in", {line.item_code for line in lines})},
			fields=["item_code", "warehouse", "actual_qty"],
		)
	}

	allocation = {}
	for line in sorted(
		lines, key=lambda d: (getdate(d.transaction_date), get_datetime(d.creation), d.parent or "", d.idx)
	):
		key = get_stock_key(line)
		conversion_factor = flt(line.conversion_factor) or 1
		pending = flt(line.qty) - flt(line.delivered_qty)
		available = min(pending, flt(stock.get(key, 0) / conversion_factor, 6))
		if frappe.get_cached_value("UOM", line.uom, "must_be_whole_number"):
			available = floor(available)
		stock[key] = stock.get(key, 0) - available * conversion_factor
		allocation[line.name] = frappe._dict(
			available_qty=available, back_order_qty=flt(pending - available, 6)
		)
	return allocation


def set_back_order_status(doc, method=None):
	own_lines = {}
	for item in doc.items:
		if needs_stock(item):
			own_lines[item.idx] = frappe._dict(
				name=("own", item.idx),
				parent=doc.name,
				idx=item.idx,
				item_code=item.item_code,
				warehouse=item.warehouse,
				qty=item.qty,
				delivered_qty=item.delivered_qty,
				uom=item.uom,
				conversion_factor=item.conversion_factor,
				transaction_date=doc.transaction_date,
				creation=doc.creation or now_datetime(),
			)

	allocation = {}
	if own_lines:
		stock_keys = {get_stock_key(line) for line in own_lines.values()}
		allocation = allocate_stock([*get_open_order_lines(stock_keys, doc.name), *own_lines.values()])

	for item in doc.items:
		allocated = allocation.get(("own", item.idx)) or frappe._dict()
		item.back_order_qty, item.line_status = get_back_order_status(item, allocated.back_order_qty)


def refresh_back_orders(stock_keys):
	"""Recalculate every open order line for the given (item, warehouse) pairs, as they share the same stock."""
	if not stock_keys:
		return
	lines = get_open_order_lines(stock_keys)
	allocation = allocate_stock(lines)
	for line in lines:
		save_back_order_status(line, allocation[line.name].back_order_qty)


def save_back_order_status(line, back_order_qty):
	back_order_qty, line_status = get_back_order_status(line, back_order_qty)
	if flt(line.back_order_qty) == back_order_qty and line.line_status == line_status:
		return
	frappe.db.set_value(
		"Sales Order Item",
		line.name,
		{"back_order_qty": back_order_qty, "line_status": line_status},
		update_modified=False,
	)


def refresh_competing_orders(doc, method=None):
	"""Submitting, cancelling, closing or holding an order changes what is left for the other orders."""
	if doc.docstatus == 0:
		return
	refresh_back_orders(
		{get_stock_key(d) for d in doc.items if d.is_stock_item and not d.delivered_by_supplier}
	)


def refresh_back_orders_for_stock(doc, method=None):
	"""Stock that comes in or goes out changes what is available for the open orders."""
	refresh_back_orders(
		{
			get_stock_key(d)
			for d in frappe.get_all(
				"Stock Ledger Entry",
				filters={"voucher_type": doc.doctype, "voucher_no": doc.name},
				fields=["item_code", "warehouse"],
				distinct=True,
			)
		}
	)


def update_sales_order_back_orders(doc, method=None):
	if doc.doctype == "Sales Invoice" and not doc.update_stock:
		return

	stock_keys = {get_stock_key(d) for d in doc.items if d.item_code}
	so_field = "against_sales_order" if doc.doctype == "Delivery Note" else "sales_order"
	so_details = {d.so_detail for d in doc.items if d.get(so_field) and d.get("so_detail")}
	if so_details:
		for line in frappe.get_all(
			"Sales Order Item",
			filters={"name": ("in", so_details)},
			fields=[
				"name",
				"item_code",
				"warehouse",
				"qty",
				"delivered_qty",
				"is_stock_item",
				"delivered_by_supplier",
				"back_order_qty",
				"line_status",
			],
		):
			if needs_stock(line):
				stock_keys.add(get_stock_key(line))
			else:
				save_back_order_status(line, 0)
	refresh_back_orders(stock_keys)


def validate_consignment_utilisation(doc, method=None):
	if not doc.get("consignment_utilisation") or doc.is_return:
		return
	if not doc.update_stock:
		frappe.throw(_("Invoices raised against a Consignment Utilisation must have 'Update Stock' enabled"))

	existing = frappe.db.get_value(
		"Sales Invoice",
		{
			"consignment_utilisation": doc.consignment_utilisation,
			"docstatus": ("<", 2),
			"is_return": 0,
			"name": ("!=", doc.name),
		},
	)
	if existing:
		frappe.throw(
			_("Consignment Utilisation {0} is already invoiced in {1}").format(doc.consignment_utilisation, existing)
		)
	validate_utilised_items(doc)


def validate_utilised_items(doc):
	"""The invoice must bill exactly what the hospital used, out of the hospital's warehouse."""
	utilisation = frappe.get_doc("Consignment Utilisation", doc.consignment_utilisation)
	if utilisation.docstatus != 1:
		frappe.throw(_("Consignment Utilisation {0} must be submitted").format(utilisation.name))
	if utilisation.customer != doc.customer:
		frappe.throw(
			_("Consignment Utilisation {0} belongs to customer {1}").format(utilisation.name, utilisation.customer)
		)

	utilised, invoiced = {}, {}
	for row in utilisation.items:
		utilised[row.item_code] = utilised.get(row.item_code, 0) + flt(row.qty)
	for row in doc.items:
		if row.item_code not in utilised and not frappe.get_cached_value("Item", row.item_code, "is_stock_item"):
			continue  # service and delivery charges may be added
		if row.warehouse != utilisation.consignment_warehouse:
			frappe.throw(
				_("Row #{0}: Warehouse must be {1}, where the consignment stock is held").format(
					row.idx, frappe.bold(utilisation.consignment_warehouse)
				)
			)
		invoiced[row.item_code] = invoiced.get(row.item_code, 0) + flt(row.stock_qty)

	for item_code in {**utilised, **invoiced}:
		utilised_qty, invoiced_qty = flt(utilised.get(item_code), 6), flt(invoiced.get(item_code), 6)
		if utilised_qty != invoiced_qty:
			frappe.throw(
				_("Invoiced qty {0} for {1} must match the qty {2} on Consignment Utilisation {3}").format(
					invoiced_qty, frappe.bold(item_code), utilised_qty, utilisation.name
				),
				title=_("Consignment Qty Mismatch"),
			)


def validate_consignment_rate(doc, method=None):
	"""Stop unpriced items. A full discount on a priced item is a deliberate choice and is allowed."""
	if not doc.get("consignment_utilisation") or doc.is_return:
		return
	for row in doc.items:
		if not (flt(row.rate) or flt(row.price_list_rate) or row.is_free_item):
			frappe.throw(
				_("Row #{0}: Set a Rate for {1} before submitting").format(row.idx, frappe.bold(row.item_code)),
				title=_("Missing Rate"),
			)


def link_consignment_utilisation(doc, method=None):
	if not doc.get("consignment_utilisation") or doc.is_return:
		return
	value = doc.name if doc.docstatus == 1 else None
	frappe.db.set_value("Consignment Utilisation", doc.consignment_utilisation, "sales_invoice", value)


def update_credited_utilisation(doc, method=None):
	"""Goods credited back into the hospital's warehouse are unused again on the Consignment Note."""
	if not doc.is_return or not doc.return_against:
		return
	utilisation = frappe.db.get_value("Sales Invoice", doc.return_against, "consignment_utilisation")
	if not utilisation:
		return

	note = frappe.get_doc(
		"Consignment Note", frappe.db.get_value("Consignment Utilisation", utilisation, "consignment_note")
	)
	note.update_consumed_qty()
	for row in note.items:
		if flt(get_note_item_balance(row), 6) < 0:
			frappe.throw(
				_("{0} cannot be cancelled: the credited qty of {1} was already used or returned on Consignment Note {2}").format(
					doc.name, frappe.bold(row.item_code), note.name
				)
			)
