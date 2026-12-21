import frappe
from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_receipt
from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note, update_status
from frappe.utils import add_days, nowdate

from tshenolo.testing import TshenoloTestCase, make_item, make_supplier
from tshenolo.tshenolo_selling.report.sales_back_order.sales_back_order import execute


class TestBackOrders(TshenoloTestCase):
	def assert_line(self, order, line_status, back_order_qty, row=0):
		item = order.reload().items[row]
		self.assertEqual((item.line_status, item.back_order_qty), (line_status, back_order_qty))

	def deliver(self, order, qty=None):
		note = make_delivery_note(order.name)
		if qty:
			note.items[0].qty = qty
		note.insert()
		note.submit()
		return note

	def test_stock_goes_to_the_oldest_order(self):
		item = make_item()
		self.add_stock(item, 10)
		first = self.make_sales_order(item, 10)
		second = self.make_sales_order(item, 10)
		self.assert_line(first, "Pending", 0)
		self.assert_line(second, "Back Order", 10)

	def test_remaining_stock_goes_to_the_next_order(self):
		item = make_item()
		self.add_stock(item, 10)
		self.make_sales_order(item, 7)
		self.assert_line(self.make_sales_order(item, 7), "Back Order", 4)

	def test_earlier_dated_order_moves_ahead(self):
		item = make_item()
		self.add_stock(item, 10)
		today = self.make_sales_order(item, 10)
		yesterday = self.make_sales_order(item, 10, date=add_days(nowdate(), -1))
		self.assert_line(yesterday, "Pending", 0)
		self.assert_line(today, "Back Order", 10)

	def test_draft_order_does_not_take_stock(self):
		item = make_item()
		self.add_stock(item, 10)
		self.make_sales_order(item, 10, submit=False)
		self.assert_line(self.make_sales_order(item, 10), "Pending", 0)

	def test_same_item_on_two_lines(self):
		item = make_item()
		self.add_stock(item, 10)
		row = {"item_code": item, "qty": 8, "rate": 1, "warehouse": self.warehouse}
		order = self.make_sales_order(item, 8, items=[row, dict(row)])
		self.assert_line(order, "Pending", 0)
		self.assert_line(order, "Back Order", 6, row=1)

	def test_cancel_hold_and_close_release_stock(self):
		item = make_item()
		self.add_stock(item, 10)
		first = self.make_sales_order(item, 10)
		second = self.make_sales_order(item, 10)
		for status, expected in (("On Hold", 0), ("Draft", 10), ("Closed", 0), ("Draft", 10)):
			update_status(status, first.name)
			self.assertEqual(second.reload().items[0].back_order_qty, expected, status)
		first.reload().cancel()
		self.assert_line(second, "Pending", 0)

	def test_box_is_converted_to_stock_uom(self):
		item = make_item(box_of=10)
		self.add_stock(item, 10)
		self.assert_line(self.make_sales_order(item, 5, uom="Box", conversion_factor=10), "Back Order", 4)

	def test_part_of_a_box_is_not_available(self):
		frappe.db.set_value("UOM", "Box", "must_be_whole_number", 1)
		frappe.clear_document_cache("UOM", "Box")
		item = make_item(box_of=10)
		self.add_stock(item, 15)
		self.assert_line(self.make_sales_order(item, 5, uom="Box", conversion_factor=10), "Back Order", 4)

	def test_delivery_and_its_cancellation(self):
		item = make_item()
		self.add_stock(item, 8)
		first = self.make_sales_order(item, 5)
		second = self.make_sales_order(item, 5)
		self.assert_line(second, "Back Order", 2)
		note = self.deliver(first)
		self.assert_line(first, "Delivered", 0)
		self.assert_line(second, "Back Order", 2)
		note.cancel()
		self.assert_line(first, "Pending", 0)
		self.assert_line(second, "Back Order", 2)

	def test_partial_delivery(self):
		item = make_item()
		self.add_stock(item, 10)
		order = self.make_sales_order(item, 10)
		self.deliver(order, 6)
		self.assert_line(order, "Partially Delivered", 0)

	def test_service_item_has_no_back_order(self):
		self.assert_line(self.make_sales_order(make_item(is_stock_item=0), 1), "Pending", 0)

	def test_report_counts_orders_hidden_by_the_filter(self):
		item = make_item()
		self.add_stock(item, 10)
		self.make_sales_order(item, 10)
		second = self.make_sales_order(item, 10)
		_columns, rows = execute({"sales_order": second.name})
		self.assertEqual([(r.available_qty, r.back_order_qty) for r in rows], [(0, 10)])

	def test_stock_movements_update_open_orders(self):
		item = make_item()
		order = self.make_sales_order(item, 10)
		self.assert_line(order, "Back Order", 10)
		entry = self.add_stock(item, 4)
		self.assert_line(order, "Back Order", 6)
		receipt = make_purchase_receipt(self.make_purchase_order(make_supplier(), item, 6).name)
		receipt.insert()
		receipt.submit()
		self.assert_line(order, "Pending", 0)
		entry.reload().cancel()
		self.assert_line(order, "Back Order", 4)

	def test_stock_reconciliation_updates_open_orders(self):
		item = make_item()
		order = self.make_sales_order(item, 10)
		frappe.get_doc(
			{
				"doctype": "Stock Reconciliation",
				"purpose": "Stock Reconciliation",
				"company": self.company,
				"expense_account": frappe.db.get_value(
					"Account", {"company": self.company, "account_type": "Stock Adjustment", "is_group": 0}
				),
				"items": [{"item_code": item, "warehouse": self.warehouse, "qty": 10, "valuation_rate": 5}],
			}
		).insert().submit()
		self.assert_line(order, "Pending", 0)
