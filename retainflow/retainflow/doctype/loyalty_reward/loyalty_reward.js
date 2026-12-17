// Copyright (c) 2026, Retainflow and contributors
// For license information, please see license.txt

frappe.ui.form.on("Loyalty Reward", {
	refresh(frm) {
		const colors = {
			Issued: "blue",
			Used: "green",
			Expired: "grey",
			Cancelled: "grey",
			Failed: "red",
			Pending: "orange",
		};
		frm.page.set_indicator(frm.doc.status, colors[frm.doc.status] || "grey");

		if (frm.doc.status === "Issued") {
			frm.add_custom_button(__("Cancel Code and Return Points"), () => {
				frappe.confirm(
					__("Deactivate {0} in Shopify and return {1} points to the customer?", [
						frm.doc.discount_code,
						frm.doc.points_cost,
					]),
					() =>
						frm.call("cancel_reward").then((r) => {
							if (!r.exc) {
								frappe.show_alert({
									message: r.message.message,
									indicator: "green",
								});
								frm.reload_doc();
							}
						})
				);
			});
		}
	},
});
