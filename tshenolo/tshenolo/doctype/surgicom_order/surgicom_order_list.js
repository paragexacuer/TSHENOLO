frappe.listview_settings["Surgicom Order"] = {
	get_indicator(doc) {
		const colors = {
			Pending: "orange",
			Imported: "green",
			Failed: "red",
			"Not Supported": "gray",
		};
		return [__(doc.status), colors[doc.status], "status,=," + doc.status];
	},
};
