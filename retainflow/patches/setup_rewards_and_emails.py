"""Typed ledger, starter rewards and the 'RetainFlow - ...' email templates."""

import frappe

STARTER_REWARDS = [
	{"reward_name": "Free shipping", "points_cost": 300, "reward_type": "Free shipping", "discount_value": 0},
	{
		"reward_name": "{amount} off",
		"points_cost": 500,
		"reward_type": "Fixed amount off",
		"discount_value": 5,
	},
	{"reward_name": "10% off", "points_cost": 900, "reward_type": "Percentage off", "discount_value": 10},
]


def execute():
	from retainflow.loyalty import recalculate_all
	from retainflow.notifications import ensure_templates

	frappe.db.sql(
		"update `tabLoyalty Points Entry` set entry_type = 'Earn' where coalesce(entry_type, '') = ''"
	)

	settings = frappe.get_single("Loyalty Settings")
	if not settings.reward_options:
		currency = frappe.db.get_single_value("Shopify Settings", "currency")
		for reward in STARTER_REWARDS:
			name = reward["reward_name"].replace(
				"{amount}", frappe.utils.fmt_money(reward["discount_value"], 0, currency).replace(" ", "")
			)
			settings.append("reward_options", {**reward, "reward_name": name, "enabled": 1})
		settings.flags.ignore_mandatory = True
		settings.save(ignore_permissions=True)  # also recalculates every customer
	else:
		recalculate_all()

	ensure_templates()
