import frappe
from frappe.utils import nowdate

from tshenolo.testing import (
	TshenoloTestCase,
	get_leaf,
	get_stock,
	make_credit_note,
	make_customer,
	make_item,
	unique,
)
from tshenolo.tshenolo_selling.doctype.consignment_note.consignment_note import (
	make_consignment_note,
	make_consignment_return,
	make_consignment_utilisation,
)
from tshenolo.tshenolo_selling.doctype.consignment_utilisation.consignment_utilisation import (
	make_sales_invoice,
)
from tshenolo.utils import get_consignment_warehouse


class TestConsignmentRequest(TshenoloTestCase):
	def setUp(self):
		super().setUp()
		self.item = make_item()
		self.add_stock(self.item, 50)

	def make_request(self, *quantities):
		sales_person = get_leaf("Sales Person") or (
			frappe.get_doc({"doctype": "Sales Person", "sales_person_name": unique("TSH Rep"), "is_group": 0})
			.insert()
			.name
		)
		request = frappe.get_doc(
			{
				"doctype": "Material Request",
				"material_request_type": "Material Transfer",
				"company": self.company,
				"transaction_date": nowdate(),
				"schedule_date": nowdate(),
				"is_consignment": 1,
				"consignment_customer": self.customer,
				"sales_person": sales_person,
				"salesperson_warehouse": self.warehouse,
				"items": [
					{"item_code": self.item, "qty": qty, "schedule_date": nowdate(), "warehouse": self.warehouse}
					for qty in quantities
				],
			}
		).insert()
		request.submit()
		return request

	def draft_note(self, request, qty=None):
		note = make_consignment_note(request.name)
		note.posting_date = nowdate()
		if qty:
			note.items[0].qty = qty
		return note.insert()

	def test_request_cannot_be_issued_twice(self):
		request = self.make_request(10)
		note = self.draft_note(request)
		note.submit()
		self.assertEqual(request.reload().status, "Transferred")
		self.assertRaisesRegex(
			frappe.ValidationError, "already been issued", make_consignment_note, request.name
		)
		self.assertEqual(get_stock(self.item, note.consignment_warehouse), 10)

	def test_two_drafts_cannot_both_be_submitted(self):
		request = self.make_request(10)
		first, second = self.draft_note(request), self.draft_note(request)
		first.submit()
		self.assertRaisesRegex(frappe.ValidationError, "still pending", second.submit)

	def test_partial_issue(self):
		request = self.make_request(10)
		self.draft_note(request, 4).submit()
		self.assertEqual(request.reload().per_ordered, 40)
		second = self.draft_note(request)
		self.assertEqual(second.items[0].qty, 6)
		second.submit()
		self.assertEqual(request.reload().per_ordered, 100)

	def test_cancelled_note_can_be_issued_again(self):
		request = self.make_request(10)
		note = self.draft_note(request)
		note.submit()
		note.reload().cancel()
		self.assertEqual((request.reload().status, request.per_ordered), ("Pending", 0))
		self.draft_note(request).submit()

	def test_same_item_requested_on_two_rows(self):
		request = self.make_request(10, 5)
		self.draft_note(request, 8).submit()
		self.assertEqual(sum(d.ordered_qty for d in request.reload().items), 13)
		self.assertEqual(sum(d.qty for d in self.draft_note(request).items), 2)

	def test_note_without_request(self):
		self.assertEqual(self.make_consignment_note(self.item, 10).status, "Issued")


class TestConsignmentInvoice(TshenoloTestCase):
	def setUp(self):
		super().setUp()
		self.item = make_item()
		self.add_stock(self.item, 20)
		self.note = self.make_consignment_note(self.item, 10)
		self.utilisation = make_consignment_utilisation(self.note.name)
		self.utilisation.items[0].qty = 4
		self.utilisation.insert()
		self.utilisation.submit()

	def make_invoice(self, rate=100):
		invoice = make_sales_invoice(self.utilisation.name)
		invoice.items[0].rate = rate
		return invoice

	def test_matching_invoice(self):
		invoice = self.make_invoice().insert()
		invoice.submit()
		self.assertEqual(get_stock(self.item, self.note.consignment_warehouse), 6)
		self.assertEqual(self.utilisation.reload().sales_invoice, invoice.name)

	def test_qty_must_match_utilisation(self):
		for qty in (3, 9):
			invoice = self.make_invoice()
			invoice.items[0].qty = qty
			self.assertRaisesRegex(frappe.ValidationError, "must match the qty", invoice.insert)

	def test_other_stock_item_is_blocked(self):
		invoice = self.make_invoice()
		invoice.append(
			"items",
			{"item_code": make_item(), "qty": 1, "rate": 5, "warehouse": self.note.consignment_warehouse},
		)
		self.assertRaisesRegex(frappe.ValidationError, "must match the qty", invoice.insert)

	def test_service_charge_is_allowed(self):
		invoice = self.make_invoice()
		invoice.append("items", {"item_code": make_item(is_stock_item=0), "qty": 1, "rate": 5})
		invoice.insert()
		invoice.submit()

	def test_other_warehouse_is_blocked(self):
		invoice = self.make_invoice()
		invoice.set_warehouse = None
		invoice.items[0].warehouse = self.warehouse
		self.assertRaisesRegex(frappe.ValidationError, "Warehouse must be", invoice.insert)

	def test_missing_rate_is_blocked_on_submit(self):
		invoice = self.make_invoice(rate=0).insert()
		self.assertRaisesRegex(frappe.ValidationError, "Set a Rate", invoice.submit)

	def credit(self, qty, **kwargs):
		invoice = self.make_invoice().insert()
		invoice.submit()
		credit = make_credit_note(invoice)
		credit.items[0].qty = -qty
		credit.update(kwargs)
		credit.insert()
		credit.submit()
		return credit

	def assert_note(self, status, utilised_qty):
		self.note.reload()
		self.assertEqual((self.note.status, self.note.items[0].utilised_qty), (status, utilised_qty))

	def test_credit_note_reduces_the_utilised_qty(self):
		credit = self.credit(3)
		self.assert_note("Partially Utilised", 1)
		self.assertEqual(get_stock(self.item, self.note.consignment_warehouse), 9)
		self.assertEqual(make_consignment_utilisation(self.note.name).items[0].qty, 9)
		credit.reload().cancel()
		self.assert_note("Partially Utilised", 4)

	def test_full_credit_reopens_the_note(self):
		self.credit(4)
		self.assert_note("Issued", 0)

	def test_price_credit_keeps_the_utilised_qty(self):
		self.credit(4, update_stock=0)
		self.assert_note("Partially Utilised", 4)

	def test_credit_cannot_be_cancelled_once_the_qty_is_used_again(self):
		credit = self.credit(4)
		make_consignment_utilisation(self.note.name).insert().submit()
		self.assert_note("Fully Utilised", 10)
		self.assertRaisesRegex(frappe.ValidationError, "already used or returned", credit.reload().cancel)


class TestConsignmentSerialNo(TshenoloTestCase):
	def setUp(self):
		super().setUp()
		self.item = make_item(has_serial_no=1)
		self.serial_nos = [unique("SN") for _ in range(3)]
		self.add_stock(self.item, 3, use_serial_batch_fields=1, serial_no="\n".join(self.serial_nos))
		self.note = self.make_consignment_note(
			self.item, 2, items=[{"item_code": self.item, "qty": 2, "serial_no": "\n".join(self.serial_nos[:2])}]
		)

	def use(self, *serial_nos, make=make_consignment_utilisation, qty=None):
		doc = make(self.note.name)
		doc.items[0].qty = qty or len(serial_nos)
		doc.items[0].serial_no = "\n".join(serial_nos)
		doc.insert()
		doc.submit()
		return doc

	def test_serial_no_is_used_once(self):
		first, second, _other = self.serial_nos
		self.use(first)
		for make in (make_consignment_utilisation, make_consignment_return):
			with self.assertRaisesRegex(frappe.ValidationError, "already used or returned"):
				self.use(first, make=make)
		self.assertEqual(make_consignment_utilisation(self.note.name).items[0].serial_no, second)
		self.use(second)
		self.assertEqual(self.note.reload().status, "Fully Utilised")

	def test_returned_serial_no_cannot_be_used(self):
		self.use(self.serial_nos[0], make=make_consignment_return)
		with self.assertRaisesRegex(frappe.ValidationError, "already used or returned"):
			self.use(self.serial_nos[0])

	def test_serial_no_must_be_on_the_note(self):
		with self.assertRaisesRegex(frappe.ValidationError, "was not issued"):
			self.use(self.serial_nos[2])

	def test_serial_nos_must_match_the_qty(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Qty is 1.0, but 2 Serial"):
			self.use(*self.serial_nos[:2], qty=1)
		with self.assertRaisesRegex(frappe.ValidationError, "entered twice"):
			self.use(self.serial_nos[0], self.serial_nos[0])

	def test_cancelled_utilisation_releases_the_serial_no(self):
		self.use(self.serial_nos[0]).reload().cancel()
		self.use(self.serial_nos[0])

	def test_credited_serial_no_can_be_used_again(self):
		first, second, _other = self.serial_nos
		invoice = make_sales_invoice(self.use(first, second).name)
		invoice.items[0].rate = 100
		invoice.insert()
		invoice.submit()
		credit = make_credit_note(invoice)
		credit.items[0].update(
			{"qty": -1, "use_serial_batch_fields": 1, "serial_no": first, "serial_and_batch_bundle": None}
		)
		credit.insert()
		credit.submit()
		self.assertEqual(self.note.reload().items[0].utilised_qty, 1)
		with self.assertRaisesRegex(frappe.ValidationError, "already used or returned"):
			self.use(second)
		self.use(first)


class TestConsignmentWarehouse(TshenoloTestCase):
	def test_hospitals_with_the_same_name(self):
		name = unique("TSH Hospital")
		customers = [make_customer(name), make_customer(name)]
		self.assertNotEqual(*customers)
		for warehouse_type in ("Consignment", "Loan"):
			warehouses = [get_consignment_warehouse(c, self.company, warehouse_type) for c in customers]
			self.assertNotEqual(*warehouses)
			self.assertEqual(
				warehouses, [get_consignment_warehouse(c, self.company, warehouse_type) for c in customers]
			)
