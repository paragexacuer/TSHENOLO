# Copyright (c) 2026, Exacuer and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class SurgicomSettings(Document):
	def validate(self):
		if self.service_url:
			self.service_url = self.service_url.strip().rstrip("/")
		if self.selling_price_list and not frappe.db.get_value(
			"Price List", self.selling_price_list, "selling"
		):
			frappe.throw(_("Price List {0} is not a selling price list").format(self.selling_price_list))
		if self.default_warehouse and self.company:
			if frappe.db.get_value("Warehouse", self.default_warehouse, "company") != self.company:
				frappe.throw(
					_("Warehouse {0} does not belong to {1}").format(self.default_warehouse, self.company)
				)
