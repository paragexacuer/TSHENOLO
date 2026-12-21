import frappe
from frappe.utils import add_days, nowdate

from tshenolo.testing import TshenoloTestCase, make_credit_note, make_item


class TestContractCredit(TshenoloTestCase):
	def setUp(self):
		super().setUp()
		self.contract = frappe.get_doc(
			{
				"doctype": "Contract",
				"party_type": "Customer",
				"party_name": self.customer,
				"start_date": add_days(nowdate(), -30),
				"end_date": nowdate(),
				"contract_value": 1000,
				"contract_terms": "Terms",
			}
		).insert()
		self.contract.submit()
		self.item = make_item(is_stock_item=0)

	def make_invoice(self):
		return frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"customer": self.customer,
				"company": self.company,
				"contract": self.contract.name,
				"items": [{"item_code": self.item, "qty": 1, "rate": 700}],
			}
		)

	def expire(self):
		frappe.db.set_value("Contract", self.contract.name, "end_date", add_days(nowdate(), -1))

	def test_invoice_can_be_credited_after_the_contract_ended(self):
		invoice = self.make_invoice().insert()
		invoice.submit()
		self.assertEqual(self.contract.reload().remaining_value, 300)
		self.expire()
		credit = make_credit_note(invoice)
		credit.insert()
		credit.submit()
		self.assertEqual(self.contract.reload().remaining_value, 1000)

	def test_new_invoice_after_the_contract_ended_is_blocked(self):
		self.expire()
		self.assertRaisesRegex(frappe.ValidationError, "outside the period", self.make_invoice().insert)
