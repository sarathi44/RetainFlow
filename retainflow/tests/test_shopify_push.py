# Copyright (c) 2026, Retainflow and Contributors
# See license.txt

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from retainflow import shopify_push

CUSTOMER_ID = "9000000101"
GID = f"gid://shopify/Customer/{CUSTOMER_ID}"
MUTATIONS = ("tagsAdd", "tagsRemove", "metafieldsSet", "metafieldsDelete")


class FakeShopify:
	"""Stands in for shopify_client.graphql and records every mutation sent."""

	def __init__(self, user_errors=None):
		self.calls = []
		self.user_errors = user_errors or []

	def __call__(self, query, variables=None):
		field = next(m for m in MUTATIONS if f"{m}(" in query)
		self.calls.append((field, variables))
		return {field: {"userErrors": self.user_errors}}

	def called(self, field):
		return [v for f, v in self.calls if f == field]


class IntegrationTestShopifyPush(IntegrationTestCase):
	def setUp(self):
		frappe.get_doc(
			{
				"doctype": "Shopify Customer",
				"shopify_customer_id": CUSTOMER_ID,
				"customer_name": "Push Test",
				"tags": "vip, rf-tier-silver, rf-tier-platinum",
			}
		).insert(ignore_permissions=True)
		self.set_loyalty("Gold", 1250)
		# never touch the live Shopify Settings single
		self.enabled = patch("retainflow.shopify_push.is_enabled", return_value=True)
		self.enabled.start()

	def tearDown(self):
		self.enabled.stop()
		frappe.db.delete("Shopify Customer", CUSTOMER_ID)
		frappe.db.commit()

	def set_loyalty(self, tier, points):
		frappe.db.set_value("Shopify Customer", CUSTOMER_ID, {"loyalty_tier": tier, "loyalty_points": points})

	def push(self, fake):
		with patch("retainflow.services.shopify_client.graphql", fake):
			return shopify_push.push_customer(CUSTOMER_ID)

	def test_push_sets_tier_tag_and_metafields(self):
		fake = FakeShopify()
		self.assertTrue(self.push(fake))

		# other program tiers and stray rf-tier-* tags go; the "vip" tag stays
		self.assertEqual(
			fake.called("tagsRemove"),
			[{"id": GID, "tags": ["rf-tier-bronze", "rf-tier-platinum", "rf-tier-silver"]}],
		)
		self.assertEqual(fake.called("tagsAdd"), [{"id": GID, "tags": ["rf-tier-gold"]}])
		metafields = {m["key"]: m for m in fake.called("metafieldsSet")[0]["metafields"]}
		self.assertEqual(metafields["points"]["value"], "1250")
		self.assertEqual(metafields["points"]["type"], "number_integer")
		self.assertEqual(metafields["tier"]["value"], "Gold")
		self.assertEqual(metafields["tier"]["namespace"], "retainflow")
		summary = json.loads(metafields["summary"]["value"])
		self.assertEqual(metafields["summary"]["type"], "json")
		self.assertEqual((summary["points"], summary["tier"]), (1250, "Gold"))
		self.assertIn("rewards", summary)
		self.assertIn("codes", summary)

		state = shopify_push.get_push_state(CUSTOMER_ID)
		self.assertEqual(state.shopify_pushed_tier, "Gold")
		self.assertEqual(state.shopify_pushed_points, 1250)
		self.assertTrue(state.shopify_pushed_at)

	def test_unchanged_customer_is_not_pushed_again(self):
		self.push(FakeShopify())
		fake = FakeShopify()
		self.assertTrue(self.push(fake))
		self.assertEqual(fake.calls, [])

		self.set_loyalty("Gold", 1300)
		self.push(fake)
		self.assertEqual(len(fake.called("metafieldsSet")), 1)

	def test_customer_without_tier_loses_tags_and_tier_metafield(self):
		self.set_loyalty(None, 0)
		fake = FakeShopify()
		self.push(fake)

		self.assertEqual(fake.called("tagsAdd"), [])
		self.assertIn("rf-tier-gold", fake.called("tagsRemove")[0]["tags"])
		self.assertEqual(fake.called("metafieldsDelete")[0]["metafields"][0]["key"], "tier")
		keys = [m["key"] for m in fake.called("metafieldsSet")[0]["metafields"]]
		self.assertEqual(sorted(keys), ["points", "summary"])

	def test_rejected_push_records_error_and_retries_later(self):
		fake = FakeShopify(user_errors=[{"field": ["tags"], "message": "Access denied"}])
		with patch("frappe.log_error"):
			self.assertFalse(self.push(fake))

		state = frappe.db.get_value(
			"Shopify Customer", CUSTOMER_ID, ["shopify_pushed_at", "shopify_push_error"], as_dict=True
		)
		self.assertIsNone(state.shopify_pushed_at)
		self.assertIn("Access denied", state.shopify_push_error)
		self.assertTrue(shopify_push.needs_push(shopify_push.get_push_state(CUSTOMER_ID)))

	def test_queue_once_per_transaction(self):
		frappe.local.retainflow_push_pending = None
		with patch("frappe.enqueue") as enqueue:
			shopify_push.queue_customer_push(CUSTOMER_ID)
			shopify_push.queue_customer_push(CUSTOMER_ID)
		self.assertEqual(enqueue.call_count, 1)
		self.assertEqual(enqueue.call_args.kwargs["customer"], CUSTOMER_ID)

	def test_nothing_queued_when_disabled(self):
		frappe.local.retainflow_push_pending = None
		with (
			patch("retainflow.shopify_push.is_enabled", return_value=False),
			patch("frappe.enqueue") as enqueue,
		):
			shopify_push.queue_customer_push(CUSTOMER_ID)
		enqueue.assert_not_called()

	def test_summary_change_alone_triggers_push(self):
		self.push(FakeShopify())
		frappe.db.set_value("Shopify Customer", CUSTOMER_ID, "birthday", "1990-05-04")
		self.assertTrue(shopify_push.needs_push(shopify_push.get_push_state(CUSTOMER_ID)))
		fake = FakeShopify()
		self.push(fake)
		summary = json.loads(
			next(m for m in fake.called("metafieldsSet")[0]["metafields"] if m["key"] == "summary")["value"]
		)
		self.assertTrue(summary["birthday_set"])
