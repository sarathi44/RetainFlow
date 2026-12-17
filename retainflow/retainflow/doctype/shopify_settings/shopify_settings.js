// Copyright (c) 2026, Retainflow and contributors
// For license information, please see license.txt

frappe.ui.form.on("Shopify Settings", {
	refresh(frm) {
		// Set indicator
		if (frm.doc.connection_status === "Connected") {
			frm.dashboard.set_headline_alert(
				__("Shopify Store Connected: {0} ({1})", [
					frm.doc.shop_name || frm.doc.shopify_url,
					frm.doc.currency || "Default Currency",
				]),
				"green"
			);
		} else if (frm.doc.connection_status === "Error") {
			frm.dashboard.set_headline_alert(
				__("Connection Error: Please re-check credentials or store URL"),
				"red"
			);
		} else {
			frm.dashboard.set_headline_alert(
				__("Shopify is not connected. Enter your credentials and test the connection."),
				"orange"
			);
		}

		// Action Buttons
		frm.add_custom_button(__("Test Connection"), () => {
			if (frm.is_dirty()) {
				frappe.msgprint(__("Please save your changes before testing the connection."));
				return;
			}
			frappe.show_alert({ message: __("Testing connection..."), indicator: "blue" });
			frm.call({
				method: "test_connection",
				doc: frm.doc,
				freeze: true,
				freeze_message: __("Connecting to Shopify..."),
				callback(r) {
					if (!r.exc && r.message) {
						frappe.msgprint({
							title: __("Connection Successful"),
							indicator: "green",
							message: __(
								"Successfully connected to <b>{0}</b> ({1})!<br>Timezone: {2}<br>Currency: {3}",
								[
									r.message.shop.shop_name,
									r.message.shop.myshopify_domain,
									r.message.shop.timezone,
									r.message.shop.currency,
								]
							),
						});
						frm.reload_doc();
					}
				},
			});
		}).addClass("btn-primary");

		frm.add_custom_button(__("Sync Orders Now"), () => {
			if (frm.doc.connection_status !== "Connected") {
				frappe.confirm(
					__(
						"The connection has not been verified yet. Do you want to proceed with syncing orders?"
					),
					() => {
						trigger_sync(frm);
					}
				);
			} else {
				trigger_sync(frm);
			}
		});

		frm.add_custom_button(__("Sync Products Now"), () => {
			if (frm.doc.connection_status !== "Connected") {
				frappe.confirm(
					__(
						"The connection has not been verified yet. Do you want to proceed with syncing products?"
					),
					() => {
						trigger_product_sync(frm);
					}
				);
			} else {
				trigger_product_sync(frm);
			}
		});

		frm.add_custom_button(__("Sync Customers Now"), () => {
			if (frm.doc.connection_status !== "Connected") {
				frappe.confirm(
					__(
						"The connection has not been verified yet. Do you want to proceed with syncing customers?"
					),
					() => {
						trigger_customer_sync(frm);
					}
				);
			} else {
				trigger_customer_sync(frm);
			}
		});

		if (frm.doc.push_loyalty_to_shopify) {
			frm.add_custom_button(__("Push Loyalty to Shopify"), () => {
				frm.call({
					method: "push_loyalty_now",
					doc: frm.doc,
					callback(r) {
						if (!r.exc && r.message) {
							frappe.show_alert({ message: r.message.message, indicator: "green" });
						}
					},
				});
			});
		}

		frm.add_custom_button(
			__("Register Webhooks"),
			() => {
				if (frm.is_dirty()) {
					frappe.msgprint(__("Please save your changes first."));
					return;
				}
				if (!frm.doc.public_site_url) {
					frappe.msgprint(__("Set the Public Site URL first."));
					return;
				}
				frm.call({
					method: "register_webhooks",
					doc: frm.doc,
					freeze: true,
					freeze_message: __("Subscribing to Shopify events..."),
					callback(r) {
						if (!r.exc && r.message) {
							frappe.msgprint({
								title: __("Webhooks"),
								indicator: r.message.errors.length ? "orange" : "green",
								message: frappe.utils
									.escape_html(r.message.message)
									.replace(/\n/g, "<br>"),
							});
							frm.reload_doc();
						}
					},
				});
			},
			__("Storefront")
		);

		frm.add_custom_button(
			__("Storefront Theme Files"),
			() => show_storefront_files(frm),
			__("Storefront")
		);

		frm.add_custom_button(
			__("View Shopify Orders"),
			() => {
				frappe.set_route("List", "Shopify Order");
			},
			__("Navigation")
		);

		frm.add_custom_button(
			__("View Shopify Products"),
			() => {
				frappe.set_route("List", "Shopify Product");
			},
			__("Navigation")
		);

		frm.add_custom_button(
			__("View Shopify Customers"),
			() => {
				frappe.set_route("List", "Shopify Customer");
			},
			__("Navigation")
		);

		frm.add_custom_button(
			__("View Sync Logs"),
			() => {
				frappe.set_route("List", "Shopify Sync Log");
			},
			__("Navigation")
		);
	},
});

function trigger_sync(frm) {
	frappe.show_alert({ message: __("Syncing orders from Shopify..."), indicator: "blue" });
	frm.call({
		method: "sync_orders_now",
		doc: frm.doc,
		freeze: true,
		freeze_message: __("Fetching orders from Shopify API..."),
		callback(r) {
			if (!r.exc && r.message) {
				frappe.msgprint({
					title: __("Sync Complete"),
					indicator: "green",
					message: __(
						"<b>{0}</b> orders processed.<br>Total orders stored: <b>{1}</b>",
						[r.message.synced_count, r.message.total_orders]
					),
				});
				frm.reload_doc();
			}
		},
	});
}

function trigger_product_sync(frm) {
	frappe.show_alert({ message: __("Syncing products from Shopify..."), indicator: "blue" });
	frm.call({
		method: "sync_products_now",
		doc: frm.doc,
		freeze: true,
		freeze_message: __("Fetching products from Shopify API..."),
		callback(r) {
			if (!r.exc && r.message) {
				frappe.msgprint({
					title: __("Product Sync Complete"),
					indicator: "green",
					message: __(
						"<b>{0}</b> products processed.<br>Total products stored: <b>{1}</b>",
						[r.message.synced_count, r.message.total_products]
					),
				});
				frm.reload_doc();
			}
		},
	});
}

function trigger_customer_sync(frm) {
	frappe.show_alert({ message: __("Syncing customers from Shopify..."), indicator: "blue" });
	frm.call({
		method: "sync_customers_now",
		doc: frm.doc,
		freeze: true,
		freeze_message: __("Fetching customers from Shopify API..."),
		callback(r) {
			if (!r.exc && r.message) {
				frappe.msgprint({
					title: __("Customer Sync Complete"),
					indicator: "green",
					message: __(
						"<b>{0}</b> customers processed.<br>Total customers stored: <b>{1}</b>",
						[r.message.synced_count, r.message.total_customers]
					),
				});
				frm.reload_doc();
			}
		},
	});
}

function show_storefront_files(frm) {
	frm.call({ method: "get_storefront_files", doc: frm.doc }).then((r) => {
		if (r.exc || !r.message) return;
		const files = r.message;
		const fields = [
			{
				fieldtype: "HTML",
				options: `<p class="text-muted">${__(
					"In Shopify admin: Online Store &rsaquo; Themes &rsaquo; &hellip; &rsaquo; Edit code. Add a new section and a new snippet with these names and paste the code. Then add the <b>RetainFlow Loyalty</b> section to a page in the theme editor."
				)}</p>`,
			},
		];
		Object.keys(files).forEach((name, i) => {
			fields.push({
				fieldname: `file_${i}`,
				fieldtype: "Code",
				label: (name.includes("badge") ? "snippets/" : "sections/") + name,
				options: "HTML",
				default: files[name],
				read_only: 1,
			});
		});
		const d = new frappe.ui.Dialog({
			title: __("Storefront Theme Files"),
			size: "extra-large",
			fields,
			primary_action_label: __("Copy Section Code"),
			primary_action() {
				frappe.utils.copy_to_clipboard(files["retainflow-loyalty.liquid"]);
			},
			secondary_action_label: __("Copy Badge Snippet"),
			secondary_action() {
				frappe.utils.copy_to_clipboard(files["retainflow-points-badge.liquid"]);
			},
		});
		d.show();
	});
}
