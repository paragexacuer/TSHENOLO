# Copyright (c) 2026, Exacuer and Contributors
# See license.txt

import json
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import get_datetime, get_system_timezone

from tshenolo.testing import TshenoloTestCase, make_item, unique
from tshenolo.tshenolo.doctype.surgicom_order.surgicom_order import import_order


def order_data(account, lines, order_type="STANDARD", **kwargs):
	return {
		"OrderNumber": unique("_Test").replace(" ", ""),
		"VendorCode": "OLO",
		"OrderCaptureDate": "2024-05-21T10:50:42",
		"Account": account,
		"ShipToNumber": "83331",
		"HospitalName": "Test Hospital",
		"ExtendedPrice": 100.0,
		"VatTotal": 15.0,
		"Total": 115.0,
		"OrderType": order_type,
		"Comments": None,
		"OrderDetails": [
			{
				"LineNumber": (i + 1) * 10,
				"NappiCode": line.get("nappi", ""),
				"StockCode": "STOCK-1",
				"PackSize": 1,
				"Quantity": line.get("qty", 2),
				"ItemDescription": "Test line",
				"LooseItem": False,
				"ProductCode": line.get("product", ""),
				"UnitPrice": line.get("price", 50.0),
				"ExtendedPrice": 100.0,
				"VatTotal": 15.0,
				"LineTotal": 115.0,
				"Batches": None,
			}
			for i, line in enumerate(lines)
		],
		"ConsignmentDetails": None,
		**kwargs,
	}


class TestSurgicomOrder(TshenoloTestCase):
	def setUp(self):
		super().setUp()
		self.account = unique("ACC").replace(" ", "")
		frappe.db.set_value("Customer", self.customer, "account_number", self.account)
		frappe.db.set_single_value(
			"Surgicom Settings",
			{
				"enable": 1,
				"service_url": "https://surgicom.test/service",
				"company": self.company,
				"default_warehouse": self.warehouse,
				"delivery_days": 3,
				"selling_price_list": None,
			},
		)
		frappe.clear_document_cache("Surgicom Settings", "Surgicom Settings")

	def tearDown(self):
		super().tearDown()
		frappe.clear_document_cache("Surgicom Settings", "Surgicom Settings")

	def test_standard_order_makes_draft_sales_order(self):
		item = make_item()
		order = import_order(order_data(self.account, [{"product": item, "qty": 3, "price": 123.45}]))

		self.assertEqual(order.status, "Imported")
		self.assertEqual(order.reference_doctype, "Sales Order")
		sales_order = frappe.get_doc("Sales Order", order.reference_name)
		self.assertEqual(sales_order.docstatus, 0)
		self.assertEqual(sales_order.customer, self.customer)
		self.assertEqual(sales_order.po_no, order.order_number)
		self.assertEqual(sales_order.custom_surgicom_order, order.name)
		row = sales_order.items[0]
		self.assertEqual((row.item_code, row.qty, row.rate), (item, 3, 123.45))
		self.assertEqual(row.custom_surgicom_line_number, 10)
		self.assertEqual(row.warehouse, self.warehouse)

	def test_item_falls_back_to_nappi_code(self):
		item = make_item(nappi_code=unique("N").replace(" ", ""))
		nappi = frappe.db.get_value("Item", item, "nappi_code")
		order = import_order(order_data(self.account, [{"product": "UNKNOWN-CODE", "nappi": nappi}]))

		self.assertEqual(order.status, "Imported")
		self.assertEqual(order.items[0].item_code, item)

	def test_missing_masters_fail_then_import_after_fixing(self):
		product = unique("PROD").replace(" ", "")
		data = order_data("NO-SUCH-ACCOUNT", [{"product": product}])
		order = import_order(data)

		self.assertEqual(order.status, "Failed")
		self.assertIn("NO-SUCH-ACCOUNT", order.error)
		self.assertIn(product, order.error)
		self.assertFalse(frappe.db.exists("Sales Order", {"custom_surgicom_order": order.name}))

		frappe.db.set_value("Customer", self.customer, "account_number", "NO-SUCH-ACCOUNT")
		make_item(item_code=product, item_name=product)
		order.process()

		self.assertEqual(order.status, "Imported")
		self.assertTrue(frappe.db.exists("Sales Order", {"custom_surgicom_order": order.name}))

	def test_order_date_with_offset_is_stored_in_system_time_zone(self):
		data = order_data(
			self.account, [{"product": make_item()}], OrderCaptureDate="2026-10-15T09:07:59+02:00"
		)
		order = import_order(data)

		expected = (
			get_datetime("2026-10-15 07:07:59")
			.replace(tzinfo=ZoneInfo("UTC"))
			.astimezone(ZoneInfo(get_system_timezone()))
			.replace(tzinfo=None)
		)
		self.assertEqual(get_datetime(order.order_date), expected)

	def test_same_order_is_imported_once(self):
		data = order_data(self.account, [{"product": make_item()}])
		first = import_order(data)
		second = import_order(data)

		self.assertEqual(first.name, second.name)
		self.assertEqual(frappe.db.count("Sales Order", {"custom_surgicom_order": first.name}), 1)

	def test_patient_details_are_not_stored(self):
		details = {
			"ConsignmentLocation": "T001",
			"ConsignmentPatientReference": "Patient Name",
			"SurgeonName": "Surgeon Name",
			"VisitNumber": "V123",
		}
		order = import_order(
			order_data(
				self.account, [{"product": make_item()}], order_type="CONSIGNMENT", ConsignmentDetails=details
			)
		)

		stored = json.loads(order.order_data)["ConsignmentDetails"]
		self.assertEqual(stored, {"ConsignmentLocation": "T001"})
		self.assertEqual(order.status, "Not Supported")
