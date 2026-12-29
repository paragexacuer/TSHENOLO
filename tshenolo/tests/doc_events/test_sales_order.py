from unittest.mock import patch

import frappe

from tshenolo.testing import make_item
from tshenolo.tests.service.test_surgicom import SurgicomTestCase
from tshenolo.tshenolo.doctype.surgicom_order.surgicom_order import import_order
from tshenolo.tshenolo.doctype.surgicom_order.test_surgicom_order import order_data


class TestSalesOrderSubmit(SurgicomTestCase):
	def test_submitting_surgicom_order_queues_response(self):
		order = import_order(order_data(self.account, [{"product": make_item()}]))

		with patch("frappe.enqueue") as enqueue:
			frappe.get_doc("Sales Order", order.reference_name).submit()

		enqueue.assert_called_once()
		self.assertEqual(enqueue.call_args.kwargs["surgicom_order"], order.name)
		self.assertTrue(enqueue.call_args.kwargs["enqueue_after_commit"])
		self.assertEqual(order.reload().response_status, "Queued")

	def test_other_sales_orders_queue_nothing(self):
		with patch("frappe.enqueue") as enqueue:
			self.make_sales_order(make_item(), 1)

		enqueue.assert_not_called()
