"""Record factories shared by the test modules. Every record gets a unique name, so no fixtures are needed."""

import frappe
from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, flt, nowdate


class TshenoloTestCase(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.company = frappe.db.get_value("Company", {}, "name")
		if not self.company:
			self.skipTest("A Company is needed")
		self.warehouse = make_warehouse(self.company)
		self.customer = make_customer()

	def tearDown(self):
		frappe.db.rollback()
		super().tearDown()

	def make_sales_order(self, item_code, qty, uom="Nos", conversion_factor=1, date=None, submit=True, **kwargs):
		date = date or nowdate()
		order = frappe.get_doc(
			{
				"doctype": "Sales Order",
				"customer": self.customer,
				"company": self.company,
				"transaction_date": date,
				"delivery_date": add_days(nowdate(), 5),
				"items": [
					{
						"item_code": item_code,
						"qty": qty,
						"rate": 100,
						"uom": uom,
						"conversion_factor": conversion_factor,
						"warehouse": self.warehouse,
					}
				],
				**kwargs,
			}
		).insert()
		if submit:
			order.submit()
		return order.reload()

	def make_consignment_note(self, item_code, qty, **kwargs):
		note = frappe.get_doc(
			{
				"doctype": "Consignment Note",
				"customer": self.customer,
				"company": self.company,
				"posting_date": nowdate(),
				"source_warehouse": self.warehouse,
				"items": [{"item_code": item_code, "qty": qty}],
				**kwargs,
			}
		).insert()
		note.submit()
		return note.reload()

	def make_purchase_order(self, supplier, item_code, qty):
		order = frappe.get_doc(
			{
				"doctype": "Purchase Order",
				"supplier": supplier,
				"company": self.company,
				"transaction_date": nowdate(),
				"schedule_date": add_days(nowdate(), 5),
				"items": [
					{
						"item_code": item_code,
						"qty": qty,
						"rate": 10,
						"warehouse": self.warehouse,
						"schedule_date": add_days(nowdate(), 5),
					}
				],
			}
		).insert()
		order.submit()
		return order

	def add_stock(self, item_code, qty, warehouse=None, **kwargs):
		entry = frappe.get_doc(
			{
				"doctype": "Stock Entry",
				"stock_entry_type": "Material Receipt",
				"purpose": "Material Receipt",
				"company": self.company,
				"items": [
					{
						"item_code": item_code,
						"qty": qty,
						"basic_rate": 50,
						"t_warehouse": warehouse or self.warehouse,
						**kwargs,
					}
				],
			}
		).insert()
		entry.submit()
		return entry


def make_credit_note(invoice):
	"""ERPNext rejects a credit note that is not later than its invoice, and tests create both in the same second."""
	credit = make_sales_return(invoice.name)
	credit.set_posting_time = 1
	credit.posting_date = add_days(invoice.posting_date, 1)
	return credit


def unique(prefix):
	return f"{prefix} {frappe.generate_hash(length=8)}"


def get_leaf(doctype):
	return frappe.db.get_value(doctype, {"is_group": 0}, "name")


def make_item(box_of=None, **kwargs):
	uoms = [{"uom": "Nos", "conversion_factor": 1}]
	if box_of:
		uoms.append({"uom": "Box", "conversion_factor": box_of})
	code = unique("TSH Item")
	return (
		frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": code,
				"item_name": code,
				"item_group": get_leaf("Item Group"),
				"stock_uom": "Nos",
				"is_stock_item": 1,
				"uoms": uoms,
				**kwargs,
			}
		)
		.insert()
		.name
	)


def make_customer(customer_name=None):
	return (
		frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": customer_name or unique("TSH Hospital"),
				"customer_type": "Company",
				"customer_group": get_leaf("Customer Group"),
				"territory": get_leaf("Territory"),
			}
		)
		.insert()
		.name
	)


def make_supplier(vetting_status="Approved"):
	return (
		frappe.get_doc(
			{
				"doctype": "Supplier",
				"supplier_name": unique("TSH Supplier"),
				"supplier_group": get_leaf("Supplier Group"),
				"vetting_status": vetting_status,
			}
		)
		.insert()
		.name
	)


def make_user():
	return (
		frappe.get_doc(
			{
				"doctype": "User",
				"email": f"{frappe.generate_hash(length=8)}@example.com",
				"first_name": "Buyer",
				"send_welcome_email": 0,
			}
		)
		.insert()
		.name
	)


def make_warehouse(company):
	return (
		frappe.get_doc({"doctype": "Warehouse", "warehouse_name": unique("TSH Store"), "company": company})
		.insert()
		.name
	)


def get_stock(item_code, warehouse):
	return flt(frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse}, "actual_qty"))
