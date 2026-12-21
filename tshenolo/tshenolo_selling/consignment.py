import frappe
from frappe import _
from frappe.utils import cint, flt


def get_note_item_balance(row):
	return flt(row.qty) - flt(row.utilised_qty) - flt(row.returned_qty)


def validate_against_consignment_note(doc):
	"""Shared validation for Consignment Utilisation and Consignment Return."""
	note = frappe.get_doc("Consignment Note", doc.consignment_note)
	if note.docstatus != 1:
		frappe.throw(_("Consignment Note {0} must be submitted").format(note.name))
	if note.customer != doc.customer:
		frappe.throw(_("Consignment Note {0} belongs to customer {1}").format(note.name, note.customer))

	doc.company = note.company
	doc.consignment_warehouse = note.consignment_warehouse

	note_items = {d.name: d for d in note.items}
	requested = {}
	for row in doc.items:
		note_item = note_items.get(row.consignment_note_item)
		if not note_item:
			frappe.throw(_("Row #{0}: Item is not on Consignment Note {1}").format(row.idx, note.name))
		row.item_code = note_item.item_code
		row.uom = note_item.uom
		if not row.batch_no and note_item.batch_no:
			row.batch_no = note_item.batch_no
		if flt(row.qty) <= 0:
			frappe.throw(_("Row #{0}: Qty must be greater than zero").format(row.idx))
		requested[row.consignment_note_item] = requested.get(row.consignment_note_item, 0) + flt(row.qty)
	validate_serial_nos(doc, note_items)

	for name, qty in requested.items():
		balance = get_note_item_balance(note_items[name])
		if qty > flt(balance, 6):
			frappe.throw(
				_("Qty {0} for {1} exceeds the balance {2} remaining on Consignment Note {3}").format(
					qty, note_items[name].item_code, balance, note.name
				)
			)

	doc.total_qty = sum(flt(d.qty) for d in doc.items)
	return note


def split_serial_nos(serial_no):
	return [d.strip() for d in (serial_no or "").replace(",", "\n").split("\n") if d.strip()]


def validate_serial_nos(doc, note_items):
	"""Every serialised unit is used or returned once, and must be one that was issued on the note."""
	consumed, seen = get_consumed_serial_nos(doc.consignment_note, doc.name), set()
	for row in doc.items:
		if not frappe.get_cached_value("Item", row.item_code, "has_serial_no"):
			continue

		serial_nos = split_serial_nos(row.serial_no)
		if len(serial_nos) != flt(row.qty):
			frappe.throw(
				_("Row #{0}: Qty is {1}, but {2} Serial No(s) are entered for {3}").format(
					row.idx, flt(row.qty), len(serial_nos), frappe.bold(row.item_code)
				)
			)

		issued = split_serial_nos(note_items[row.consignment_note_item].serial_no)
		for serial_no in serial_nos:
			if serial_no in seen:
				frappe.throw(_("Row #{0}: Serial No {1} is entered twice").format(row.idx, serial_no))
			seen.add(serial_no)
			if serial_no in consumed:
				frappe.throw(
					_("Row #{0}: Serial No {1} was already used or returned on {2}").format(
						row.idx, frappe.bold(serial_no), consumed[serial_no]
					),
					title=_("Serial No Already Used"),
				)
			if issued and serial_no not in issued:
				frappe.throw(
					_("Row #{0}: Serial No {1} was not issued on Consignment Note {2}").format(
						row.idx, frappe.bold(serial_no), doc.consignment_note
					)
				)


def get_consumed_serial_nos(consignment_note, exclude=None):
	"""{serial no: document} for everything used or returned on this note and not credited back since."""
	consumed = {}
	for doctype in ("Consignment Utilisation", "Consignment Return"):
		for name in frappe.get_all(
			doctype,
			filters={"consignment_note": consignment_note, "docstatus": 1, "name": ("!=", exclude or "")},
			pluck="name",
			order_by="creation",
		):
			credited = {
				serial_no
				for credit in (get_credited_rows(name) if doctype == "Consignment Utilisation" else [])
				for serial_no in credit.serial_nos
			}
			for serial_no in frappe.get_all(
				"Consignment Transaction Item", filters={"parent": name, "parenttype": doctype}, pluck="serial_no"
			):
				consumed.update({d: name for d in split_serial_nos(serial_no) if d not in credited})
	return consumed


def get_credited_rows(utilisation):
	"""Rows credited back into the hospital's warehouse. A credit without stock only corrects the price."""
	rows = frappe.db.sql(
		"""
		select sii.item_code, abs(sii.stock_qty) as qty, sii.serial_no, sii.batch_no, sii.serial_and_batch_bundle
		from `tabSales Invoice Item` sii
		inner join `tabSales Invoice` credit on credit.name = sii.parent
		inner join `tabSales Invoice` si on si.name = credit.return_against
		inner join `tabConsignment Utilisation` cu on cu.name = si.consignment_utilisation
		where cu.name = %s and credit.docstatus = 1 and credit.is_return = 1 and credit.update_stock = 1
			and sii.warehouse = cu.consignment_warehouse
		order by credit.creation, sii.idx
		""",
		utilisation,
		as_dict=True,
	)
	for row in rows:
		row.serial_nos = split_serial_nos(row.serial_no)
		if row.serial_and_batch_bundle:
			entries = frappe.get_all(
				"Serial and Batch Entry",
				filters={"parent": row.serial_and_batch_bundle},
				fields=["serial_no", "batch_no"],
			)
			row.serial_nos = row.serial_nos or [d.serial_no for d in entries if d.serial_no]
			row.batch_no = row.batch_no or next((d.batch_no for d in entries if d.batch_no), None)
	return rows


def get_credited_qty(consignment_note):
	"""Credited qty per Consignment Note Item, matched on serial no, then batch, then item."""
	totals = {}
	for utilisation in frappe.get_all(
		"Consignment Utilisation", filters={"consignment_note": consignment_note, "docstatus": 1}, pluck="name"
	):
		credits = get_credited_rows(utilisation)
		if not credits:
			continue
		used = frappe.get_all(
			"Consignment Transaction Item",
			filters={"parent": utilisation, "parenttype": "Consignment Utilisation"},
			fields=["consignment_note_item", "item_code", "qty", "serial_no", "batch_no"],
			order_by="idx",
		)
		for credit in credits:
			serial_nos, pending = set(credit.serial_nos), flt(credit.qty)
			matches = [d for d in used if d.item_code == credit.item_code]
			if serial_nos:
				for row in matches:
					qty = len(serial_nos & set(split_serial_nos(row.serial_no)))
					add_credit(totals, row, qty)
					pending -= qty
			else:
				matches.sort(key=lambda d: cint(d.batch_no != credit.batch_no))
			for row in matches:
				qty = min(max(pending, 0), flt(row.qty))
				add_credit(totals, row, qty)
				pending -= qty
	return totals


def add_credit(totals, row, qty):
	row.qty = flt(row.qty) - qty
	totals[row.consignment_note_item] = totals.get(row.consignment_note_item, 0) + qty


def get_issued_qty(material_request, exclude_note=None):
	"""Qty per item already issued to the hospital on submitted Consignment Notes for this request."""
	return dict(
		frappe.db.sql(
			"""
			select cni.item_code, sum(cni.qty)
			from `tabConsignment Note Item` cni
			inner join `tabConsignment Note` cn on cn.name = cni.parent
			where cn.material_request = %s and cn.docstatus = 1 and cn.name != %s
			group by cni.item_code
			""",
			(material_request, exclude_note or ""),
		)
	)


def validate_against_material_request(note):
	"""A request can be issued in parts, but never for more than was requested."""
	if not note.material_request:
		return
	if note.docstatus == 1:
		# serialise submits, so two notes cannot both use the same pending qty
		frappe.db.get_value("Material Request", note.material_request, "name", for_update=True)

	requested, current = {}, {}
	for row in frappe.get_all(
		"Material Request Item", filters={"parent": note.material_request}, fields=["item_code", "stock_qty"]
	):
		requested[row.item_code] = requested.get(row.item_code, 0) + flt(row.stock_qty)
	for row in note.items:
		current[row.item_code] = current.get(row.item_code, 0) + flt(row.qty)

	issued = get_issued_qty(note.material_request, note.name)
	for item_code, qty in current.items():
		pending = max(flt(requested.get(item_code)) - flt(issued.get(item_code)), 0)
		if flt(qty, 6) > flt(pending, 6):
			frappe.throw(
				_("Qty {0} for {1} exceeds the qty {2} still pending on Material Request {3}").format(
					qty, frappe.bold(item_code), pending, note.material_request
				),
				title=_("Request Already Issued"),
			)


def get_request_row_issued_qty(material_request):
	"""Spread the issued qty over the rows of the request, as an item can be on it more than once."""
	issued = get_issued_qty(material_request.name)
	row_qty = {}
	for row in material_request.items:
		row_qty[row.name] = min(flt(issued.get(row.item_code)), flt(row.stock_qty))
		issued[row.item_code] = flt(issued.get(row.item_code)) - row_qty[row.name]
	return row_qty


def update_material_request_status(name):
	if not name:
		return
	material_request = frappe.get_doc("Material Request", name)
	for row_name, qty in get_request_row_issued_qty(material_request).items():
		frappe.db.set_value("Material Request Item", row_name, "ordered_qty", qty)
	material_request.reload()
	material_request.update_per_ordered()
	material_request.update_requested_qty()


@frappe.whitelist()
def get_pending_items(consignment_note):
	note = frappe.get_doc("Consignment Note", consignment_note)
	note.check_permission("read")
	consumed = get_consumed_serial_nos(note.name)
	return {
		"customer": note.customer,
		"company": note.company,
		"source_warehouse": note.source_warehouse,
		"items": [
			{
				"consignment_note_item": d.name,
				"item_code": d.item_code,
				"item_name": d.item_name,
				"qty": get_note_item_balance(d),
				"uom": d.uom,
				"serial_no": "\n".join(s for s in split_serial_nos(d.serial_no) if s not in consumed),
				"batch_no": d.batch_no,
			}
			for d in note.items
			if get_note_item_balance(d) > 0
		],
	}
