"""
Settings fields added with rewards and emails get their defaults: Frappe only
applies defaults to new documents, and saving the settings stores them as empty.
"""

import frappe

NEW_FIELDS = {
	"Loyalty Settings": (
		"redemption_enabled",
		"reward_code_prefix",
		"reward_expiry_days",
		"refund_points_on_expiry",
		"email_points_earned",
		"email_tier_upgrade",
		"email_reward_issued",
		"email_birthday_bonus",
		"email_downgrade_warning",
		"email_nudge",
	),
	"Shopify Settings": ("app_proxy_path",),
}


def execute():
	for doctype, fieldnames in NEW_FIELDS.items():
		meta = frappe.get_meta(doctype)
		for fieldname in fieldnames:
			df = meta.get_field(fieldname)
			if df and df.default is not None and not frappe.db.get_single_value(doctype, fieldname):
				frappe.db.set_single_value(doctype, fieldname, df.default)
	frappe.clear_document_cache("Loyalty Settings", "Loyalty Settings")
