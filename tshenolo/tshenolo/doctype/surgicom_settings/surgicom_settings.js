// Copyright (c) 2026, Exacuer and contributors
// For license information, please see license.txt

const SURGICOM = "tshenolo.service.surgicom";

frappe.ui.form.on("Surgicom Settings", {
	setup(frm) {
		frm.set_query("selling_price_list", () => ({ filters: { selling: 1, enabled: 1 } }));
		frm.set_query("default_warehouse", () => ({
			filters: { company: frm.doc.company, is_group: 0 },
		}));
	},

	refresh(frm) {
		if (!frm.doc.enable) return;

		frm.add_custom_button(__("Generate Token"), async () => {
			if (frm.is_dirty()) await frm.save();
			await frappe.call({
				method: `${SURGICOM}.generate_token`,
				freeze: true,
				freeze_message: __("Generating token..."),
			});
			await frm.reload_doc();
			frappe.show_alert({ message: __("Token generated"), indicator: "green" });
		});

		frm.add_custom_button(
			__("Fetch Outstanding Orders"),
			async () => {
				if (frm.is_dirty()) await frm.save();
				const { message: result } = await frappe.call({
					method: `${SURGICOM}.fetch_outstanding_orders`,
					freeze: true,
					freeze_message: __("Fetching orders..."),
				});
				await frm.reload_doc();
				const counts = Object.entries(result.summary)
					.map(([status, count]) => `${__(status)}: ${count}`)
					.join(", ");
				frappe.msgprint({
					title: __("Surgicom Orders"),
					message: result.received
						? __("{0} orders received. {1}", [result.received, counts])
						: __("No outstanding orders"),
					primary_action: {
						label: __("View Surgicom Orders"),
						action: () => frappe.set_route("List", "Surgicom Order"),
					},
				});
			},
			__("Orders")
		);

		frm.add_custom_button(
			__("Fetch Order by Number"),
			() => {
				frappe.prompt(
					{
						fieldname: "order_number",
						fieldtype: "Data",
						label: __("Order Number"),
						reqd: 1,
					},
					async ({ order_number }) => {
						const { message: name } = await frappe.call({
							method: `${SURGICOM}.fetch_order`,
							args: { order_number },
							freeze: true,
							freeze_message: __("Fetching order..."),
						});
						frappe.set_route("Form", "Surgicom Order", name);
					},
					__("Fetch Surgicom Order"),
					__("Fetch")
				);
			},
			__("Orders")
		);
	},
});
