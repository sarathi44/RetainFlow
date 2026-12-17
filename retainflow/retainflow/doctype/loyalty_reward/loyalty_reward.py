# Copyright (c) 2026, Retainflow and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class LoyaltyReward(Document):
	@frappe.whitelist()
	def cancel_reward(self):
		"""Deactivate the code in Shopify and give the customer their points back."""
		from retainflow.rewards import cancel_reward

		cancel_reward(self.name)
		return {"message": "Code deactivated and points returned."}
