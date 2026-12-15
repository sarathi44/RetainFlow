# Copyright (c) 2026, Retainflow and Contributors
# See license.txt

import base64
import hashlib
import hmac
import math
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, flt, getdate, nowdate

from retainflow import loyalty, notifications, rewards, storefront, webhooks

CUSTOMER_ID = "9000000201"
ORDER_ID = "9000000301"
SECRET = "test-secret"


def balance(customer=CUSTOMER_ID):
	return frappe.db.get_value(
		"Shopify Customer",
		customer,
		[
			"loyalty_points",
			"points_earned",
			"points_redeemed",
			"eligible_spend",
			"eligible_orders",
			"loyalty_tier",
		],
		as_dict=True,
	)


def entries(entry_type=None):
	filters = {"shopify_customer": CUSTOMER_ID}
	if entry_type:
		filters["entry_type"] = entry_type
	return frappe.get_all(
		"Loyalty Points Entry", filters=filters, fields=["entry_type", "points", "eligible_amount", "remarks"]
	)


class IntegrationTestLoyaltyFlows(IntegrationTestCase):
	def setUp(self):
		frappe.get_doc(
			{
				"doctype": "Shopify Customer",
				"shopify_customer_id": CUSTOMER_ID,
				"customer_name": "Flow Test",
				"email": "flow.test@example.com",
				"accepts_marketing": 1,
			}
		).insert(ignore_permissions=True)
		self.settings = loyalty.get_settings()
		self.rate = flt(self.settings.points_per_unit)
		self.cheapest = rewards.get_reward_options()[0]

	def tearDown(self):
		frappe.db.rollback()
		for doctype, field in (
			("Loyalty Points Entry", "shopify_customer"),
			("Loyalty Reward", "shopify_customer"),
			("Shopify Order", "shopify_customer_id"),
		):
			frappe.db.delete(doctype, {field: CUSTOMER_ID})
		frappe.db.delete("Shopify Customer", CUSTOMER_ID)
		frappe.db.commit()

	def make_order(self, subtotal=200.0, status="paid", order_id=ORDER_ID, codes=""):
		return frappe.get_doc(
			{
				"doctype": "Shopify Order",
				"shopify_order_id": order_id,
				"shopify_order_name": f"#{order_id[-4:]}",
				"order_date": frappe.utils.now_datetime(),
				"financial_status": status,
				"shopify_customer": CUSTOMER_ID,
				"shopify_customer_id": CUSTOMER_ID,
				"customer_name": "Flow Test",
				"currency": "USD",
				"subtotal_price": subtotal,
				"total_price": subtotal,
				"discount_codes": codes,
			}
		).insert(ignore_permissions=True)

	def give_points(self, points):
		loyalty.adjust_points(CUSTOMER_ID, points, "test points")

	# --- refunds and cancellations ---

	def test_partial_refund_takes_back_points_and_spend(self):
		order = self.make_order(200)
		earned = balance().loyalty_points
		self.assertEqual(
			earned,
			math.floor(200 * self.rate * loyalty.get_multiplier(balance().loyalty_tier) + 1e-9) or earned,
		)

		order.financial_status = "partially_refunded"
		order.subtotal_price = 50
		order.save(ignore_permissions=True)

		adjustment = entries(loyalty.ORDER_ADJUSTMENT)
		self.assertEqual(len(adjustment), 1)
		self.assertEqual(flt(adjustment[0].eligible_amount), -150)
		self.assertEqual(adjustment[0].remarks, "Order partly refunded")
		self.assertEqual(flt(balance().eligible_spend), 50)
		self.assertLess(balance().loyalty_points, earned)

		# saving again changes nothing
		order.save(ignore_permissions=True)
		self.assertEqual(len(entries(loyalty.ORDER_ADJUSTMENT)), 1)

	def test_cancelled_order_reverses_everything(self):
		order = self.make_order(200)
		order.order_status = "cancelled"
		order.save(ignore_permissions=True)
		b = balance()
		self.assertEqual((b.loyalty_points, flt(b.eligible_spend), b.eligible_orders), (0, 0, 0))

	def test_order_first_seen_partly_refunded_still_earns(self):
		self.make_order(80, status="partially_refunded")
		self.assertEqual(len(entries(loyalty.EARN)), 1)
		self.assertEqual(flt(balance().eligible_spend), 80)

	# --- manual adjustment ---

	def test_manual_adjustment_needs_reason_and_counts_as_earned(self):
		self.assertRaises(frappe.ValidationError, loyalty.adjust_points, CUSTOMER_ID, 50, "")
		self.give_points(120)
		self.give_points(-20)
		b = balance()
		self.assertEqual((b.loyalty_points, b.points_earned), (100, 100))

	# --- redemption ---

	def test_redeem_spends_points_issues_code_and_keeps_tier(self):
		self.give_points(self.cheapest.points_cost + 10)
		tier_before = balance().loyalty_tier
		with patch(
			"retainflow.services.shopify_client.create_customer_discount",
			return_value="gid://shopify/DiscountCodeNode/1",
		) as create:
			result = rewards.redeem(CUSTOMER_ID, self.cheapest.name, source="Storefront")

		kwargs = create.call_args.kwargs
		self.assertEqual(kwargs["customer_id"], CUSTOMER_ID)
		self.assertEqual(kwargs["code"], result["code"])
		self.assertTrue(result["code"].startswith((self.settings.reward_code_prefix or "RF") + "-"))
		b = balance()
		self.assertEqual(b.loyalty_points, 10)
		self.assertEqual(b.points_redeemed, self.cheapest.points_cost)
		self.assertEqual(b.points_earned, self.cheapest.points_cost + 10)
		self.assertEqual(b.loyalty_tier, tier_before)

		reward = frappe.get_doc("Loyalty Reward", {"discount_code": result["code"]})
		self.assertEqual((reward.status, reward.source), ("Issued", "Storefront"))
		self.assertEqual(rewards.active_codes(CUSTOMER_ID)[0]["code"], result["code"])

	def test_redeem_without_enough_points_is_refused(self):
		self.give_points(self.cheapest.points_cost - 1)
		with patch("retainflow.services.shopify_client.create_customer_discount") as create:
			self.assertRaises(frappe.ValidationError, rewards.redeem, CUSTOMER_ID, self.cheapest.name)
		create.assert_not_called()

	def test_failed_code_creation_returns_points(self):
		self.give_points(self.cheapest.points_cost)
		with (
			patch(
				"retainflow.services.shopify_client.create_customer_discount",
				side_effect=Exception("no scope"),
			),
			patch.object(frappe.db, "commit"),
			patch("frappe.log_error"),
		):
			self.assertRaises(frappe.ValidationError, rewards.redeem, CUSTOMER_ID, self.cheapest.name)

		self.assertEqual(balance().loyalty_points, self.cheapest.points_cost)
		reward = frappe.get_all(
			"Loyalty Reward", filters={"shopify_customer": CUSTOMER_ID}, fields=["status", "error"]
		)
		self.assertEqual(reward[0].status, "Failed")
		self.assertIn("no scope", reward[0].error)

	def redeemed_code(self):
		self.give_points(self.cheapest.points_cost)
		with patch("retainflow.services.shopify_client.create_customer_discount", return_value="gid://x/1"):
			return rewards.redeem(CUSTOMER_ID, self.cheapest.name)["code"]

	def test_order_using_code_marks_it_used(self):
		code = self.redeemed_code()
		self.make_order(100, codes=code.lower())
		reward = frappe.get_doc("Loyalty Reward", {"discount_code": code})
		self.assertEqual((reward.status, reward.used_in_order), ("Used", ORDER_ID))
		self.assertEqual(rewards.active_codes(CUSTOMER_ID), [])

	def test_expired_code_returns_points(self):
		code = self.redeemed_code()
		frappe.db.set_value("Loyalty Reward", {"discount_code": code}, "expires_on", add_days(nowdate(), -5))
		self.assertEqual(rewards.expire_rewards(), 1)
		self.assertEqual(frappe.db.get_value("Loyalty Reward", {"discount_code": code}, "status"), "Expired")
		if self.settings.refund_points_on_expiry:
			self.assertEqual(balance().loyalty_points, self.cheapest.points_cost)

	def test_cancel_reward_deactivates_and_refunds(self):
		code = self.redeemed_code()
		name = frappe.db.get_value("Loyalty Reward", {"discount_code": code})
		with patch("retainflow.services.shopify_client.deactivate_discount") as deactivate:
			rewards.cancel_reward(name)
		deactivate.assert_called_once_with("gid://x/1")
		self.assertEqual(frappe.db.get_value("Loyalty Reward", name, "status"), "Cancelled")
		self.assertEqual(balance().loyalty_points, self.cheapest.points_cost)

	# --- birthday ---

	def test_birthday_bonus_once_a_year(self):
		perk = loyalty.get_tier_perk(balance().loyalty_tier) or loyalty.get_tier_perk(
			loyalty.get_tiers()[0].tier_name
		)
		frappe.db.set_value("Shopify Customer", CUSTOMER_ID, "loyalty_tier", perk.tier)
		frappe.db.set_value("Tier Perk", perk.name, "birthday_bonus", 75)
		frappe.clear_document_cache("Tier Perks", "Tier Perks")
		loyalty.set_birthday(CUSTOMER_ID, "1990-03-14")
		self.assertRaises(frappe.ValidationError, loyalty.set_birthday, CUSTOMER_ID, "1991-01-01")

		today = getdate("2026-03-14")
		loyalty.award_birthday_bonuses(today)
		loyalty.award_birthday_bonuses(today)
		bonus = entries(loyalty.BIRTHDAY_BONUS)
		self.assertEqual([e.points for e in bonus], [75])

	def test_leap_day_birthday(self):
		self.assertTrue(loyalty.is_birthday("2000-02-29", "2027-02-28"))
		self.assertFalse(loyalty.is_birthday("2000-02-29", "2028-02-28"))
		self.assertTrue(loyalty.is_birthday("2000-02-29", "2028-02-29"))

	# --- storefront (App Proxy) ---

	def test_proxy_signature(self):
		# example from Shopify's App Proxy documentation
		params = {
			"extra": ["1", "2"],
			"logged_in_customer_id": [""],
			"path_prefix": ["/apps/awesome_reviews"],
			"shop": ["shop-name.myshopify.com"],
			"timestamp": ["1317327555"],
		}
		message = storefront.proxy_message(params)
		self.assertEqual(
			message,
			"extra=1,2logged_in_customer_id=path_prefix=/apps/awesome_reviewsshop=shop-name.myshopify.comtimestamp=1317327555",
		)
		params["signature"] = [hmac.new(b"hush", message.encode(), hashlib.sha256).hexdigest()]
		self.assertTrue(storefront.verify_signature(params, "hush"))
		self.assertFalse(storefront.verify_signature(params, "wrong"))

	def proxy_call(self, method="GET", **form):
		params = {"logged_in_customer_id": [CUSTOMER_ID], "timestamp": [str(int(time.time()))]}
		message = storefront.proxy_message(params)
		params["signature"] = [hmac.new(SECRET.encode(), message.encode(), hashlib.sha256).hexdigest()]
		frappe.local.form_dict = frappe._dict(form)
		with (
			patch("retainflow.storefront.signed_params", return_value=params),
			patch("retainflow.storefront.get_configured_credentials", return_value=("s", "id", SECRET)),
			patch(
				"frappe.db.get_single_value",
				side_effect=lambda dt, f, *a, **k: 1 if f == "enable_storefront_proxy" else None,
			),
			patch.object(frappe.db, "commit"),
			patch.object(frappe.local, "request", SimpleNamespace(method=method), create=True),
		):
			return storefront.proxy()

	def test_proxy_summary_and_redeem(self):
		self.give_points(self.cheapest.points_cost)
		out = self.proxy_call()
		self.assertTrue(out["ok"])
		self.assertEqual(out["summary"]["points"], self.cheapest.points_cost)
		self.assertEqual(out["summary"]["history"][0]["type"], "Adjustment")

		with patch("retainflow.services.shopify_client.create_customer_discount", return_value="gid://x/2"):
			out = self.proxy_call("POST", action="redeem", option=self.cheapest.name)
		self.assertTrue(out["ok"])
		self.assertEqual(out["summary"]["codes"][0]["code"], out["reward"]["code"])
		self.assertEqual(out["summary"]["points"], 0)

		# not enough points now: a readable error, not an exception
		out = self.proxy_call("POST", action="redeem", option=self.cheapest.name)
		self.assertFalse(out["ok"])
		self.assertIn("needs", out["error"])

	def test_proxy_rejects_bad_signature(self):
		frappe.local.form_dict = frappe._dict()
		with (
			patch(
				"retainflow.storefront.signed_params",
				return_value={"logged_in_customer_id": [CUSTOMER_ID], "signature": ["bad"]},
			),
			patch("retainflow.storefront.get_configured_credentials", return_value=("s", "id", SECRET)),
			patch("frappe.db.get_single_value", return_value=1),
		):
			self.assertRaises(frappe.PermissionError, storefront.proxy)

	# --- webhooks ---

	def test_webhook_hmac(self):
		body = b'{"id": 1}'
		good = base64.b64encode(hmac.new(SECRET.encode(), body, hashlib.sha256).digest()).decode()
		self.assertTrue(webhooks.verify_hmac(body, good, SECRET))
		self.assertFalse(webhooks.verify_hmac(body + b" ", good, SECRET))
		self.assertFalse(webhooks.verify_hmac(body, None, SECRET))

	def test_refund_webhook_resyncs_order(self):
		with (
			patch("retainflow.webhooks.get_configured_credentials", return_value=("shop", "id", SECRET)),
			patch("retainflow.shopify_api.sync_order_by_id") as sync,
			patch.object(frappe.db, "commit"),
		):
			webhooks.process("refunds/create", {"order_id": 123, "id": 9})
		sync.assert_called_once_with("123")

	# --- emails ---

	def test_points_email_rendered_and_muted_on_import(self):
		with (
			patch(
				"retainflow.notifications.is_enabled",
				side_effect=lambda e: not frappe.flags.retainflow_mute_notifications,
			),
			patch("frappe.sendmail") as sendmail,
		):
			self.make_order(200)
			self.assertEqual(sendmail.call_count, 1)
			kwargs = sendmail.call_args.kwargs
			self.assertEqual(kwargs["recipients"], ["flow.test@example.com"])
			self.assertIn("points", kwargs["subject"])
			self.assertIn("Flow", kwargs["message"])

			with loyalty.muted_notifications():
				self.make_order(100, order_id="9000000302")
			self.assertEqual(sendmail.call_count, 1)

	def test_emails_off_by_default_switch(self):
		frappe.flags.retainflow_mute_notifications = False
		with patch("frappe.get_cached_doc", return_value=frappe._dict(send_customer_emails=0)):
			self.assertFalse(notifications.is_enabled("points_earned"))

	# --- sync paging ---

	def test_first_sync_follows_every_page(self):
		page1 = MagicMock(status_code=200, links={"next": {"url": "https://x/next"}})
		page1.json.return_value = {"orders": [{"id": 1}]}
		page2 = MagicMock(status_code=200, links={})
		page2.json.return_value = {"orders": [{"id": 2}]}
		from retainflow import shopify_api

		with patch("retainflow.shopify_api.requests.get", side_effect=[page1, page2]):
			records = shopify_api.fetch_shopify_records(
				"https://x/orders.json", {}, {"limit": 250}, "orders", "orders"
			)
		self.assertEqual([r["id"] for r in records], [1, 2])
