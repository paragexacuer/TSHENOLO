# Copyright (c) 2026, Exacuer and contributors
# For license information, please see license.txt

import frappe
import requests
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

API_BASE_URL = "https://services.nettworx.co.za"
TOKEN_PATH = "/Surgicom.Services.SupplierInterfaces.Tshenolo_Dev/token"
GRANT_TYPE = "password"


class SurgicomSettings(Document):
	pass


@frappe.whitelist(methods=["POST"])
def generate_token():
	"""Fetch a new access token from Surgicom and store it in Surgicom Settings."""
	frappe.only_for("System Manager")

	settings = frappe.get_doc("Surgicom Settings")
	if not settings.enable:
		frappe.throw(_("Surgicom integration is disabled"))
	if not settings.username or not settings.password:
		frappe.throw(_("Username and password are required"))

	response = None
	try:
		response = requests.post(
			f"{API_BASE_URL}{TOKEN_PATH}",
			data={
				"grant_type": GRANT_TYPE,
				"username": settings.username,
				"password": settings.get_password("password"),
			},
			timeout=30,
		)
		response.raise_for_status()
		token = response.json().get("access_token")
	except (requests.RequestException, ValueError):
		# Pass the message explicitly: the default traceback includes local variables
		# in developer mode, which would expose the password in the request body.
		message = frappe.get_traceback()
		if response is not None and not response.ok:
			message += f"\n\nResponse:\n{response.text[:2000]}"
		frappe.log_error(title="Surgicom token generation failed", message=message)
		frappe.throw(_("Could not generate Surgicom token. See Error Log for details."))

	if not token:
		frappe.throw(_("Surgicom did not return an access token"))

	settings.token = token
	settings.token_refreshed_on = now_datetime()
	settings.save()
