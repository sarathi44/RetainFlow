// Copyright (c) 2026, Retainflow and contributors
// For license information, please see license.txt

frappe.ui.form.on("Shopify Customer", {
	refresh(frm) {
		// Set state indicator
		const state_color =
			{
				enabled: "green",
				invited: "orange",
				disabled: "grey",
			}[frm.doc.state] || "grey";

		frm.page.set_indicator(
			frm.doc.state ? frm.doc.state.toUpperCase() : "UNKNOWN",
			state_color
		);

		// Button: Open in Shopify Admin
		if (frm.doc.shopify_customer_url) {
			frm.add_custom_button(__("Open in Shopify Admin"), () => {
				window.open(frm.doc.shopify_customer_url, "_blank");
			}).addClass("btn-primary");
		}

		if (!frm.is_new()) {
			frm.dashboard.add_indicator(
				__("{0} points", [frm.doc.loyalty_points || 0]),
				(frm.doc.loyalty_points || 0) > 0 ? "blue" : "grey"
			);
			if (frm.doc.loyalty_tier) {
				frm.dashboard.add_indicator(frm.doc.loyalty_tier, "green");
			}

			frm.add_custom_button(__("Issue Reward"), () => issue_reward(frm), __("Loyalty"));
			frm.add_custom_button(__("Adjust Points"), () => adjust_points(frm), __("Loyalty"));
			frm.add_custom_button(
				__("Points History"),
				() =>
					frappe.set_route("List", "Loyalty Points Entry", {
						shopify_customer: frm.doc.name,
					}),
				__("Loyalty")
			);
			frm.add_custom_button(
				__("Reward Codes"),
				() =>
					frappe.set_route("List", "Loyalty Reward", { shopify_customer: frm.doc.name }),
				__("Loyalty")
			);
			frm.add_custom_button(
				__("Customer Page"),
				() => window.open(`/customers/${encodeURIComponent(frm.doc.name)}`, "_blank"),
				__("Loyalty")
			);
		}

		// Button: Shopify Settings
		frm.add_custom_button(
			__("Shopify Settings"),
			() => {
				frappe.set_route("Form", "Shopify Settings");
			},
			__("Actions")
		);
	},
});

function adjust_points(frm) {
	const d = new frappe.ui.Dialog({
		title: __("Adjust Points for {0}", [frm.doc.customer_name]),
		fields: [
			{
				fieldname: "points",
				fieldtype: "Int",
				label: __("Points"),
				reqd: 1,
				description: __("Use a negative number to deduct. Current balance: {0}", [
					frm.doc.loyalty_points || 0,
				]),
			},
			{
				fieldname: "reason",
				fieldtype: "Data",
				label: __("Reason"),
				reqd: 1,
				description: __("Shown in the customer's points history on the storefront."),
			},
		],
		primary_action_label: __("Save"),
		primary_action(values) {
			frappe
				.call("retainflow.rewards.adjust_points", {
					customer: frm.doc.name,
					points: values.points,
					reason: values.reason,
				})
				.then((r) => {
					if (r.exc) return;
					d.hide();
					frappe.show_alert({
						message: __("New balance: {0} points", [r.message.balance]),
						indicator: "green",
					});
					frm.reload_doc();
				});
		},
	});
	d.show();
}

function issue_reward(frm) {
	frappe.call("retainflow.rewards.get_reward_choices", { customer: frm.doc.name }).then((r) => {
		if (r.exc) return;
		const { balance, enabled, options } = r.message;
		if (!enabled) {
			frappe.msgprint(__("Redemption is turned off in Loyalty Settings."));
			return;
		}
		if (!options.length) {
			frappe.msgprint(__("Add rewards in Loyalty Settings > Rewards first."));
			return;
		}
		const d = new frappe.ui.Dialog({
			title: __("Issue Reward to {0}", [frm.doc.customer_name]),
			fields: [
				{
					fieldname: "option",
					fieldtype: "Select",
					label: __("Reward"),
					reqd: 1,
					options: options.map((o) => ({
						value: o.name,
						label: `${o.reward_name} (${o.points_cost} pts) - ${o.description}`,
					})),
					description: __("Balance: {0} points. The points are deducted now.", [
						balance,
					]),
				},
			],
			primary_action_label: __("Issue Code"),
			primary_action(values) {
				frappe
					.call({
						method: "retainflow.rewards.issue_reward",
						args: { customer: frm.doc.name, option: values.option },
						freeze: true,
						freeze_message: __("Creating discount code in Shopify..."),
					})
					.then((res) => {
						if (res.exc) return;
						d.hide();
						const reward = res.message;
						frappe.msgprint({
							title: __("Reward Issued"),
							indicator: "green",
							message: __(
								"Code <b>{0}</b> ({1}){2}. It works once, only for this customer. Balance: {3} points.",
								[
									frappe.utils.escape_html(reward.code),
									frappe.utils.escape_html(reward.description),
									reward.expires_on
										? __(", valid until {0}", [
												frappe.datetime.str_to_user(reward.expires_on),
										  ])
										: "",
									reward.balance,
								]
							),
						});
						frm.reload_doc();
					});
			},
		});
		d.show();
	});
}
