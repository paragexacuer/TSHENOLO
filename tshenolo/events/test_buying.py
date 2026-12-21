import frappe
from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_receipt
from frappe.utils import nowdate

from tshenolo.testing import TshenoloTestCase, make_item, make_supplier
from tshenolo.tshenolo_buying.doctype.advance_shipping_notice import advance_shipping_notice as asn_module


class TestReceiptSupplier(TshenoloTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.set_single_value("Tshenolo Settings", "enforce_supplier_vetting", 1)
		frappe.clear_document_cache("Tshenolo Settings", "Tshenolo Settings")

	def direct_receipt(self, supplier):
		return frappe.get_doc(
			{
				"doctype": "Purchase Receipt",
				"supplier": supplier,
				"company": self.company,
				"posting_date": nowdate(),
				"items": [{"item_code": make_item(), "qty": 1, "rate": 10, "warehouse": self.warehouse}],
			}
		)

	def test_direct_receipt_needs_a_vetted_supplier(self):
		receipt = self.direct_receipt(make_supplier("Pending"))
		self.assertRaisesRegex(frappe.ValidationError, "is not vetted", receipt.insert)
		self.direct_receipt(make_supplier()).insert().submit()

	def test_approved_order_can_be_received_after_approval_is_withdrawn(self):
		supplier = make_supplier()
		order = self.make_purchase_order(supplier, make_item(), 5)
		frappe.db.set_value("Supplier", supplier, "vetting_status", "Pending")
		make_purchase_receipt(order.name).insert().submit()


class TestReceiptAgainstASN(TshenoloTestCase):
	def setUp(self):
		super().setUp()
		self.order = self.make_purchase_order(make_supplier(), make_item(), 10)

	def ship(self, qty):
		asn = asn_module.make_advance_shipping_notice(self.order.name)
		asn.dispatch_date = nowdate()
		asn.items[0].qty = qty
		asn.insert()
		asn.submit()
		return asn

	def receive(self, qty, asn=None):
		receipt = (
			asn_module.make_purchase_receipt(asn.name) if asn else make_purchase_receipt(self.order.name)
		)
		receipt.items[0].qty = receipt.items[0].received_qty = qty
		receipt.insert()
		receipt.submit()
		return receipt

	def assert_asn(self, asn, status, received_qty):
		asn.reload()
		self.assertEqual((asn.status, asn.items[0].received_qty), (status, received_qty))

	def test_receipt_from_order_updates_the_asn(self):
		asn = self.ship(6)
		first = self.receive(4)
		self.assertEqual(first.items[0].asn, asn.name)
		self.assert_asn(asn, "Partially Received", 4)
		self.receive(2)
		self.assert_asn(asn, "Received", 6)
		first.reload().cancel()
		self.assert_asn(asn, "Partially Received", 2)

	def test_one_receipt_for_two_shipments(self):
		first, second = self.ship(6), self.ship(4)
		receipt = self.receive(10)
		self.assert_asn(first, "Received", 6)
		self.assert_asn(second, "Received", 4)
		receipt.reload().cancel()
		self.assert_asn(first, "In Transit", 0)
		self.assert_asn(second, "In Transit", 0)

	def test_receipt_before_the_asn_is_not_counted(self):
		self.receive(4)
		asn = self.ship(6)
		self.assert_asn(asn, "In Transit", 0)
		self.receive(1, asn)
		self.assert_asn(asn, "Partially Received", 1)

	def test_receipt_from_the_asn_keeps_its_own_link(self):
		first, second = self.ship(6), self.ship(4)
		self.receive(4, second)
		self.assert_asn(first, "In Transit", 0)
		self.assert_asn(second, "Received", 4)
