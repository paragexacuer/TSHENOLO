// Copyright (c) 2026, Exacuer and contributors
// For license information, please see license.txt

frappe.ui.form.on("Surgicom Settings", {
	refresh(frm) {
		if (!frm.doc.enable) return;

		frm.add_custom_button(__("Generate Token"), async () => {
			if (frm.is_dirty()) await frm.save();
			await frappe.call({
				method: "tshenolo.tshenolo.doctype.surgicom_settings.surgicom_settings.generate_token",
				freeze: true,
				freeze_message: __("Generating token..."),
			});
			await frm.reload_doc();
			frappe.show_alert({ message: __("Token generated"), indicator: "green" });
		});
	},
});
