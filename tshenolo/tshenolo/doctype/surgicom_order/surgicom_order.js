// Copyright (c) 2026, Exacuer and contributors
// For license information, please see license.txt

frappe.ui.form.on("Surgicom Order", {
	refresh(frm) {
		frm.disable_save();
		if (!frappe.user.has_role("System Manager")) return;

		if (frm.doc.reference_doctype === "Sales Order" && frm.doc.response_status !== "Queued") {
			const label =
				frm.doc.response_status === "Sent"
					? __("Send Response Again")
					: __("Send Response");
			frm.add_custom_button(label, async () => {
				const { message: status } = await frappe.call({
					method: "tshenolo.service.surgicom.send_response",
					args: { surgicom_order: frm.doc.name },
					freeze: true,
					freeze_message: __("Sending response to Surgicom..."),
				});
				await frm.reload_doc();
				frappe.show_alert({
					message: __("Response: {0}", [__(status)]),
					indicator: status === "Sent" ? "green" : "red",
				});
			});
		}

		if (frm.doc.reference_name) return;

		frm.add_custom_button(__("Process Again"), async () => {
			const { message: status } = await frm.call({ method: "process_again", freeze: true });
			await frm.reload_doc();
			frappe.show_alert({
				message: __("Order status: {0}", [__(status)]),
				indicator: status === "Imported" ? "green" : "red",
			});
		});
	},
});
