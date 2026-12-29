# Copyright (c) 2026, Exacuer and Contributors
# See license.txt

import frappe

from tshenolo.testing import TshenoloTestCase


class TestSurgicomSettings(TshenoloTestCase):
	def tearDown(self):
		super().tearDown()
		frappe.clear_document_cache("Surgicom Settings", "Surgicom Settings")

	def settings(self, **values):
		doc = frappe.get_doc("Surgicom Settings")
		doc.update({"enable": 0, "selling_price_list": None, "default_warehouse": None, **values})
		return doc

	def test_service_url_is_trimmed(self):
		doc = self.settings(service_url=" https://surgicom.test/service/ ")
		doc.save()
		self.assertEqual(doc.service_url, "https://surgicom.test/service")

	def test_buying_price_list_is_refused(self):
		buying = frappe.db.get_value("Price List", {"buying": 1, "selling": 0})
		if not buying:
			self.skipTest("A buying-only Price List is needed")
		with self.assertRaisesRegex(frappe.ValidationError, "not a selling price list"):
			self.settings(selling_price_list=buying).save()

	def test_warehouse_of_another_company_is_refused(self):
		other = frappe.db.get_value("Warehouse", {"company": ("!=", self.company), "is_group": 0})
		if not other:
			self.skipTest("A Warehouse of a second Company is needed")
		with self.assertRaisesRegex(frappe.ValidationError, "does not belong"):
			self.settings(company=self.company, default_warehouse=other).save()
