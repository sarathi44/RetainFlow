# Copyright (c) 2026, Retainflow and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class LoyaltySettings(Document):
	def validate(self):
		seen = set()
		for tier in self.tiers:
			key = (tier.tier_name or "").strip().lower()
			if key in seen:
				frappe.throw(_("Tier {0} is listed more than once").format(tier.tier_name))
			seen.add(key)

		for reward in self.reward_options:
			if (reward.points_cost or 0) <= 0:
				frappe.throw(_("Reward {0}: points must be more than 0").format(reward.reward_name))
			if reward.reward_type == "Percentage off" and not 0 < (reward.discount_value or 0) <= 100:
				frappe.throw(_("Reward {0}: percentage must be between 1 and 100").format(reward.reward_name))
			if reward.reward_type == "Fixed amount off" and (reward.discount_value or 0) <= 0:
				frappe.throw(_("Reward {0}: enter the amount off").format(reward.reward_name))
		self.reward_options.sort(key=lambda r: r.points_cost or 0)
		for i, reward in enumerate(self.reward_options, start=1):
			reward.idx = i

		# keep tiers ordered by threshold so the lowest is the entry tier
		self.tiers.sort(key=lambda t: t.threshold or 0)
		for i, tier in enumerate(self.tiers, start=1):
			tier.idx = i

	def on_update(self):
		from retainflow.loyalty import recalculate_all

		frappe.clear_document_cache("Loyalty Settings", "Loyalty Settings")
		# one perks row per tier
		frappe.get_single("Tier Perks").save(ignore_permissions=True)
		recalculate_all()
