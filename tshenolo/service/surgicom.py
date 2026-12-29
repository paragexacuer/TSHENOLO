"""Surgicom (Nettworx) order integration: fetch hospital orders and send Tshenolo's response."""

import frappe
import requests
from frappe import _
from frappe.utils import cint, flt, getdate, now_datetime

from tshenolo.tshenolo.doctype.surgicom_order.surgicom_order import import_order

TOKEN_TIMEOUT_SECONDS = 30
API_TIMEOUT_SECONDS = 60
GRANT_TYPE = "password"
TOKEN_PATH = "/token"
OUTSTANDING_ORDERS_PATH = "/api/Orders/GetOutstandingOrders"
ORDER_PATH = "/api/Orders/GetOrder"
RESPONSE_PATH = "/api/Response/SaveResponse"

# Surgicom uses this when there is no back order date.
NO_DATE = "0001-01-01T00:00:00"
# The only line status seen in Surgicom's samples. Back orders are told through BackorderQuantity.
LINE_ACCEPTED = "ItemAccepted"


class SurgicomAuthError(Exception):
	"""Surgicom refused the token."""


class SurgicomClient:
	def __init__(self):
		self.settings = frappe.get_single("Surgicom Settings")
		if not self.settings.enable:
			frappe.throw(_("Surgicom integration is disabled"))
		if not self.settings.service_url:
			frappe.throw(_("Set the Service URL in Surgicom Settings"))

	def refresh_token(self) -> str:
		"""Fetch a new access token and store it in Surgicom Settings."""
		if not self.settings.username or not self.settings.password:
			frappe.throw(_("Username and password are required"))

		response = None
		try:
			response = requests.post(
				f"{self.settings.service_url}{TOKEN_PATH}",
				data={
					"grant_type": GRANT_TYPE,
					"username": self.settings.username,
					"password": self.settings.get_password("password"),
				},
				timeout=TOKEN_TIMEOUT_SECONDS,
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

		self.settings.token = token
		self.settings.token_refreshed_on = now_datetime()
		# The integration stores its own token; callers have already been checked.
		self.settings.save(ignore_permissions=True)
		return token

	def post(self, path: str, payload: dict | None = None):
		"""POST to the Surgicom API and return the parsed JSON. A refused token is renewed once."""
		token = self.settings.get_password("token", raise_exception=False) or self.refresh_token()
		try:
			return self._post(path, token, payload)
		except SurgicomAuthError:
			return self._post(path, self.refresh_token(), payload)

	def _post(self, path: str, token: str, payload: dict | None):
		response = None
		try:
			response = requests.post(
				f"{self.settings.service_url}{path}",
				json=payload,
				headers={"Authorization": f"Bearer {token}"},
				timeout=API_TIMEOUT_SECONDS,
			)
			if response.status_code == 401:
				raise SurgicomAuthError
			response.raise_for_status()
			return response.json() if response.content else None
		except (requests.RequestException, ValueError):
			message = frappe.get_traceback()
			if response is not None:
				message += f"\n\nResponse:\n{response.text[:2000]}"
			frappe.log_error(title=f"Surgicom request failed: {path}", message=message)
			detail = f" (HTTP {response.status_code}: {response.text[:300]})" if response is not None else ""
			frappe.throw(_("Surgicom request failed{0}. See Error Log for details.").format(detail))

	def get_outstanding_orders(self) -> list:
		orders = self.post(OUTSTANDING_ORDERS_PATH) or []
		if not isinstance(orders, list):
			frappe.throw(_("Surgicom returned an unexpected response for outstanding orders"))
		return orders

	def get_order(self, order_number: str) -> dict:
		order = self.post(ORDER_PATH, {"OrderNumber": order_number})
		if not order or not isinstance(order, dict):
			frappe.throw(_("Surgicom did not return order {0}").format(order_number))
		return order

	def save_response(self, payload: dict):
		return self.post(RESPONSE_PATH, payload)


@frappe.whitelist(methods=["POST"])
def generate_token() -> None:
	frappe.only_for("System Manager")
	SurgicomClient().refresh_token()


@frappe.whitelist(methods=["POST"])
def fetch_outstanding_orders() -> dict:
	"""Import every outstanding Surgicom order. Returns a count per status."""
	frappe.only_for("System Manager")
	orders = SurgicomClient().get_outstanding_orders()

	summary = {}
	for data in orders:
		# One bad order must not stop the rest; it is logged and counted as failed.
		frappe.db.savepoint("surgicom_fetch")
		try:
			status = import_order(data).status
		except Exception:
			frappe.db.rollback(save_point="surgicom_fetch")
			frappe.log_error(title=f"Surgicom order {data.get('OrderNumber')} could not be stored")
			status = "Failed"
		summary[status] = summary.get(status, 0) + 1

	frappe.db.set_single_value("Surgicom Settings", "last_data_synced_on", now_datetime())
	return {"received": len(orders), "summary": summary}


@frappe.whitelist(methods=["POST"])
def fetch_order(order_number: str) -> str:
	"""Import one order by number, for orders that are not in the outstanding list."""
	frappe.only_for("System Manager")
	order_number = (order_number or "").strip()
	if not order_number:
		frappe.throw(_("Order Number is required"))
	return import_order(SurgicomClient().get_order(order_number)).name


@frappe.whitelist(methods=["POST"])
def send_response(surgicom_order: str) -> str:
	"""Send, or send again, the response for one Surgicom Order."""
	frappe.only_for("System Manager")
	return deliver_response(surgicom_order)


def queue_response(surgicom_order: str) -> None:
	settings = frappe.get_cached_doc("Surgicom Settings")
	if not (settings.enable and settings.send_response_on_submit):
		return
	frappe.db.set_value(
		"Surgicom Order", surgicom_order, {"response_status": "Queued", "response_error": None}
	)
	frappe.enqueue(
		"tshenolo.service.surgicom.deliver_response",
		queue="short",
		surgicom_order=surgicom_order,
		job_id=f"surgicom_response::{surgicom_order}",
		deduplicate=True,
		enqueue_after_commit=True,
	)


def deliver_response(surgicom_order: str) -> str:
	"""Send the response and record the outcome on the Surgicom Order. Never raises."""
	order = frappe.get_doc("Surgicom Order", surgicom_order)
	frappe.db.savepoint("surgicom_response")
	try:
		payload = build_response(order)
		frappe.db.set_value("Surgicom Order", order.name, "response_data", frappe.as_json(payload, indent=2))
		SurgicomClient().save_response(payload)
	except Exception as e:
		frappe.db.rollback(save_point="surgicom_response")
		frappe.clear_messages()
		if not isinstance(e, frappe.ValidationError):
			frappe.log_error(
				title=f"Surgicom response {order.name} failed",
				reference_doctype=order.doctype,
				reference_name=order.name,
			)
		error = frappe.utils.strip_html(str(e)) or _("Unexpected error. See Error Log for details.")
		frappe.db.set_value(
			"Surgicom Order", order.name, {"response_status": "Failed", "response_error": error}
		)
	else:
		frappe.db.set_value(
			"Surgicom Order",
			order.name,
			{"response_status": "Sent", "response_sent_on": now_datetime(), "response_error": None},
		)
	return frappe.db.get_value("Surgicom Order", order.name, "response_status")


def build_response(order) -> dict:
	if order.reference_doctype != "Sales Order" or not order.reference_name:
		frappe.throw(_("Surgicom Order {0} has no Sales Order").format(order.name))
	sales_order = frappe.get_doc("Sales Order", order.reference_name)
	if sales_order.docstatus != 1:
		frappe.throw(_("Submit Sales Order {0} before sending the response").format(sales_order.name))

	# VAT is spread over the lines in proportion to their value, the same way the order total carries it.
	vat_rate = (
		flt(sales_order.total_taxes_and_charges) / flt(sales_order.net_total) if sales_order.net_total else 0
	)
	so_lines = {
		cint(row.custom_surgicom_line_number): row
		for row in sales_order.items
		if row.custom_surgicom_line_number
	}
	lines = [build_line(row, so_lines.get(cint(row.line_number)), vat_rate) for row in order.items]

	extended = sum(line["ExtendedPrice"] for line in lines)
	vat = sum(line["VatTotal"] for line in lines)
	return {
		"OrderNumber": order.order_number,
		"VendorCode": order.vendor_code,
		"VendorReference": sales_order.name,
		"ResponseType": order.order_type,
		"ResponseDate": now_datetime().replace(microsecond=0).isoformat(),
		"ExtendedPrice": round(extended, 2),
		"VatTotal": round(vat, 2),
		"Total": round(extended + vat, 2),
		"OrderLineStatus": get_order_status(lines),
		"Comments": None,
		"OrderResponseDetails": lines,
	}


def build_line(ordered, so_line, vat_rate: float) -> dict:
	"""One response line per ordered line. A line removed from the Sales Order is reported as not supplied."""
	if so_line:
		unit_price = flt(so_line.rate)
		back_order = min(flt(so_line.get("back_order_qty")), flt(so_line.qty))
		delivered = flt(so_line.qty) - back_order
		eta = so_line.get("eta") or so_line.delivery_date
	else:
		unit_price, back_order, delivered, eta = flt(ordered.unit_price), 0, 0, None

	extended = round(delivered * unit_price, 2)
	vat = round(extended * vat_rate, 2)
	return {
		"LineNumber": cint(ordered.line_number),
		"NappiCode": ordered.nappi_code,
		"StockCode": ordered.stock_code,
		"ProductCode": ordered.product_code,
		"PackSize": as_number(flt(ordered.pack_size)),
		"Quantity": as_number(flt(ordered.quantity)),
		"QuantityDelivered": as_number(delivered),
		"BackorderQuantity": as_number(back_order),
		"BackorderDeliveryDate": f"{getdate(eta).isoformat()}T00:00:00" if back_order and eta else NO_DATE,
		"BackorderComments": None,
		"ItemDescription": ordered.item_description,
		"LooseItem": bool(ordered.loose_item),
		"UnitPrice": unit_price,
		"ExtendedPrice": extended,
		"VatTotal": vat,
		"LineTotal": round(extended + vat, 2),
		"LineStatus": LINE_ACCEPTED,
		"Comments": None if so_line else "Not supplied",
	}


def as_number(value: float):
	"""Surgicom quantities are integers: send whole numbers without a decimal part."""
	return int(value) if float(value).is_integer() else value


def get_order_status(lines: list) -> str:
	"""The order statuses from Surgicom's Response specification."""
	ordered = sum(line["Quantity"] for line in lines)
	delivered = sum(line["QuantityDelivered"] for line in lines)
	back_order = sum(line["BackorderQuantity"] for line in lines)
	if delivered >= ordered:
		return "Complete"
	if back_order:
		return "Full Backorder" if not delivered else "Partial Backorder"
	return "Full Regret" if not delivered else "Partial Regret"
