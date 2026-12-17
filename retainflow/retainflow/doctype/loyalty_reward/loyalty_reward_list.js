frappe.listview_settings["Loyalty Reward"] = {
	get_indicator(doc) {
		const colors = {
			Issued: "blue",
			Used: "green",
			Expired: "gray",
			Cancelled: "gray",
			Failed: "red",
			Pending: "orange",
		};
		return [__(doc.status), colors[doc.status] || "gray", `status,=,${doc.status}`];
	},
};
