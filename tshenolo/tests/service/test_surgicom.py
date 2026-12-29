import json
from unittest.mock import MagicMock, patch

import frappe
import requests
from frappe.utils import add_days, nowdate

from tshenolo.service import surgicom
from tshenolo.testing import TshenoloTestCase, make_item, unique
from tshenolo.tshenolo.doctype.surgicom_order.surgicom_order import import_order
from tshenolo.tshenolo.doctype.surgicom_order.test_surgicom_order import order_data

SERVICE_URL = "https://surgicom.test/service"


def http_response(status_code=200, body=None):
	response = MagicMock(status_code=status_code, ok=status_code < 400, text=json.dumps(body))
	response.content = response.text.encode()
	response.json.return_value = body
	if status_code >= 400:
		response.raise_for_status.side_effect = requests.HTTPError(str(status_code))
	return response


class SurgicomTestCase(TshenoloTestCase):
	def setUp(self):
		super().setUp()
		self.account = unique("_Test ACC").replace(" ", "")
		frappe.db.set_value("Customer", self.customer, "account_number", self.account)
		frappe.db.set_single_value(
			"Surgicom Settings",
			{
				"enable": 1,
				"service_url": SERVICE_URL,
				"company": self.company,
				"default_warehouse": self.warehouse,
				"selling_price_list": None,
				"delivery_days": 3,
				"send_response_on_submit": 1,
			},
		)
		frappe.clear_document_cache("Surgicom Settings", "Surgicom Settings")

	def tearDown(self):
		super().tearDown()
		frappe.clear_document_cache("Surgicom Settings", "Surgicom Settings")


@patch("tshenolo.service.surgicom.requests.post")
class TestSurgicomClient(SurgicomTestCase):
	def test_request_has_timeout_and_token(self, post):
		post.return_value = http_response(body=[])
		with patch("frappe.model.document.Document.get_password", return_value="_test-token"):
			surgicom.SurgicomClient().get_outstanding_orders()

		self.assertEqual(post.call_args.args[0], f"{SERVICE_URL}/api/Orders/GetOutstandingOrders")
		self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer _test-token")
		self.assertIn("timeout", post.call_args.kwargs)

	def test_refused_token_is_renewed_once(self, post):
		post.side_effect = [http_response(401), http_response(body=[])]
		with (
			patch("frappe.model.document.Document.get_password", return_value="_test-old"),
			patch.object(surgicom.SurgicomClient, "refresh_token", return_value="_test-new") as refresh,
		):
			self.assertEqual(surgicom.SurgicomClient().get_outstanding_orders(), [])

		refresh.assert_called_once()
		self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer _test-new")

	def test_failed_request_shows_surgicom_error(self, post):
		post.return_value = http_response(400, {"Message": "Unknown order"})
		with patch("frappe.model.document.Document.get_password", return_value="_test-token"):
			with self.assertRaisesRegex(frappe.ValidationError, "HTTP 400.*Unknown order"):
				surgicom.SurgicomClient().get_order("_Test-404")

	def test_timeout_is_reported(self, post):
		post.side_effect = requests.Timeout
		with patch("frappe.model.document.Document.get_password", return_value="_test-token"):
			self.assertRaises(frappe.ValidationError, surgicom.SurgicomClient().get_outstanding_orders)

	def test_disabled_integration_is_refused(self, post):
		frappe.db.set_single_value("Surgicom Settings", "enable", 0)
		self.assertRaisesRegex(frappe.ValidationError, "disabled", surgicom.SurgicomClient)
		post.assert_not_called()


class TestFetchOrders(SurgicomTestCase):
	def test_bad_order_does_not_stop_the_rest(self):
		good = order_data(self.account, [{"product": make_item()}])
		with patch.object(surgicom.SurgicomClient, "get_outstanding_orders", return_value=[{}, good]):
			result = surgicom.fetch_outstanding_orders()

		self.assertEqual(result, {"received": 2, "summary": {"Failed": 1, "Imported": 1}})
		self.assertTrue(frappe.db.exists("Surgicom Order", good["OrderNumber"]))

	def test_fetching_twice_imports_once(self):
		data = order_data(self.account, [{"product": make_item()}])
		with patch.object(surgicom.SurgicomClient, "get_outstanding_orders", return_value=[data]):
			surgicom.fetch_outstanding_orders()
			surgicom.fetch_outstanding_orders()

		self.assertEqual(frappe.db.count("Sales Order", {"custom_surgicom_order": data["OrderNumber"]}), 1)

	def test_user_without_role_cannot_fetch(self):
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user("Guest")
		self.assertRaises(frappe.PermissionError, surgicom.fetch_order, "_Test-1")
		self.assertRaises(frappe.PermissionError, surgicom.fetch_outstanding_orders)
		self.assertRaises(frappe.PermissionError, surgicom.send_response, "_Test-1")

	def test_blank_order_number_is_refused(self):
		self.assertRaisesRegex(frappe.ValidationError, "Order Number", surgicom.fetch_order, " ")


class TestSurgicomResponse(SurgicomTestCase):
	def import_and_submit(self, lines):
		order = import_order(order_data(self.account, lines))
		self.assertEqual(order.status, "Imported", order.error)
		sales_order = frappe.get_doc("Sales Order", order.reference_name)
		with patch("frappe.enqueue"):
			sales_order.submit()
		return order.reload(), sales_order.reload()

	def send(self, order):
		with patch.object(surgicom.SurgicomClient, "save_response") as save:
			status = surgicom.deliver_response(order.name)
		return status, (save.call_args.args[0] if save.called else None)

	def test_complete_order(self):
		item = make_item()
		self.add_stock(item, 10)
		order, sales_order = self.import_and_submit([{"product": item, "qty": 4, "price": 50}])

		status, payload = self.send(order)

		self.assertEqual(status, "Sent")
		self.assertEqual(payload["OrderNumber"], order.order_number)
		self.assertEqual(payload["VendorReference"], sales_order.name)
		self.assertEqual(payload["OrderLineStatus"], "Complete")
		self.assertEqual(payload["ExtendedPrice"], 200)
		line = payload["OrderResponseDetails"][0]
		self.assertEqual(
			(line["LineNumber"], line["Quantity"], line["QuantityDelivered"], line["BackorderQuantity"]),
			(10, 4, 4, 0),
		)
		self.assertIsInstance(line["QuantityDelivered"], int)
		self.assertEqual(line["BackorderDeliveryDate"], surgicom.NO_DATE)
		self.assertEqual(line["LineStatus"], "ItemAccepted")

		order.reload()
		self.assertEqual(order.response_status, "Sent")
		self.assertTrue(order.response_sent_on)
		self.assertEqual(json.loads(order.response_data)["VendorReference"], sales_order.name)

	def test_back_order_is_reported_with_eta(self):
		in_stock, short = make_item(), make_item()
		self.add_stock(in_stock, 5)
		self.add_stock(short, 1)
		order, sales_order = self.import_and_submit(
			[{"product": in_stock, "qty": 2}, {"product": short, "qty": 3}]
		)
		eta = add_days(nowdate(), 10)
		frappe.db.set_value("Sales Order Item", sales_order.items[1].name, "eta", eta)

		_status, payload = self.send(order)

		self.assertEqual(payload["OrderLineStatus"], "Partial Backorder")
		line = payload["OrderResponseDetails"][1]
		self.assertEqual((line["QuantityDelivered"], line["BackorderQuantity"]), (1, 2))
		self.assertEqual(line["BackorderDeliveryDate"], f"{eta}T00:00:00")

	def test_failure_is_recorded_not_raised(self):
		item = make_item()
		self.add_stock(item, 5)
		order, _sales_order = self.import_and_submit([{"product": item}])

		with patch.object(
			surgicom.SurgicomClient,
			"save_response",
			side_effect=frappe.ValidationError("HTTP 400: bad request"),
		):
			status = surgicom.deliver_response(order.name)

		self.assertEqual(status, "Failed")
		self.assertIn("HTTP 400", order.reload().response_error)

	def test_draft_sales_order_is_not_sent(self):
		order = import_order(order_data(self.account, [{"product": make_item()}]))

		status, payload = self.send(order)

		self.assertEqual(status, "Failed")
		self.assertIsNone(payload)

	def test_queue_response_respects_setting(self):
		order = import_order(order_data(self.account, [{"product": make_item()}]))
		frappe.db.set_single_value("Surgicom Settings", "send_response_on_submit", 0)
		frappe.clear_document_cache("Surgicom Settings", "Surgicom Settings")

		with patch("frappe.enqueue") as enqueue:
			surgicom.queue_response(order.name)

		enqueue.assert_not_called()
		self.assertEqual(order.reload().response_status, "Not Sent")
