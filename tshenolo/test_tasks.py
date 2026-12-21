from unittest.mock import patch

import frappe
from frappe.utils import add_days, nowdate

from tshenolo.tasks import create_supplier_follow_up_todos
from tshenolo.testing import TshenoloTestCase, make_item, make_supplier, make_user
from tshenolo.utils import notify_users


class TestSupplierFollowUpTodos(TshenoloTestCase):
	def test_overdue_alert_is_readable_and_sent_once(self):
		order = frappe.get_doc(
			{
				"doctype": "Purchase Order",
				"supplier": make_supplier(),
				"company": self.company,
				"transaction_date": add_days(nowdate(), -5),
				"schedule_date": add_days(nowdate(), -2),
				"items": [
					{
						"item_code": make_item(),
						"qty": 5,
						"rate": 10,
						"warehouse": self.warehouse,
						"schedule_date": add_days(nowdate(), -2),
					}
					for _ in range(2)
				],
			}
		).insert()
		order.submit()

		user = make_user()
		with patch("tshenolo.tasks.get_buyers", return_value=[user]), patch("frappe.sendmail") as sendmail:
			for _ in range(3):
				create_supplier_follow_up_todos()

		todos = frappe.get_all("ToDo", {"reference_name": order.name}, pluck="description")
		self.assertEqual(len(todos), 1)
		self.assertIn("has 2 item(s) overdue", todos[0])
		sent = [c for c in sendmail.call_args_list if c.kwargs["reference_name"] == order.name]
		self.assertEqual(len(sent), 1)


class TestNotifyUsers(TshenoloTestCase):
	def test_todo_is_kept_without_an_email_account(self):
		user = make_user()
		with (
			patch("frappe.sendmail", side_effect=frappe.OutgoingEmailError("No email account")),
			patch("frappe.log_error") as log_error,  # Error Log rows outlive the rollback
		):
			notified = notify_users([user], "Customer", self.customer, "Alert")
		self.assertEqual(notified, [user])
		self.assertTrue(frappe.db.exists("ToDo", {"reference_name": self.customer, "description": "Alert"}))
		log_error.assert_called_once()
