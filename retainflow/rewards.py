"""
Redeeming points for rewards.

A reward is a single-use Shopify discount code that only the redeeming customer
can use (Loyalty Settings > Rewards lists what can be bought and for how many
points). Redeeming spends the points straight away with a Redemption entry;
the points come back (Redemption Refund) when the code cannot be created in
Shopify, when the merchant cancels it, or, if Loyalty Settings says so, when it
expires unused. A code is marked Used when a synced order carries it.

Customers redeem from the storefront (retainflow.storefront, through the
Shopify App Proxy); the merchant can also issue a reward from the Shopify
Customer form.
"""

import secrets
from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import add_days, cint, flt, get_system_timezone, getdate, now_datetime, nowdate

from retainflow.loyalty import (
	REDEMPTION,
	REDEMPTION_REFUND,
	get_settings,
	post_entry,
	queue_shopify_push,
	update_customer,
)

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I
CODE_LENGTH = 8
# an order placed on a code's last day may sync a day later
EXPIRY_GRACE_DAYS = 1


def get_reward_options(settings=None) -> list:
	settings = settings or get_settings()
	return sorted(
		(r for r in settings.reward_options if cint(r.enabled) and cint(r.points_cost) > 0),
		key=lambda r: cint(r.points_cost),
	)


def find_option(option: str, settings=None):
	"""A reward option by its row name or its reward name."""
	for r in get_reward_options(settings):
		if option in (r.name, r.reward_name):
			return r
	frappe.throw("This reward is not available.")


def money_text(value, currency: str | None = None) -> str:
	"""Compact money for shoppers: $5, $7.50, 12 AED."""
	symbol = frappe.db.get_value("Currency", currency, "symbol", cache=True) if currency else None
	amount = f"{flt(value):,.2f}".removesuffix(".00")
	return f"{symbol}{amount}" if symbol else f"{amount} {currency or ''}".strip()


def describe_option(option, currency: str | None = None) -> str:
	"""e.g. '$5 off orders over $50'."""
	if option.reward_type == "Free shipping":
		text = "Free shipping"
	elif option.reward_type == "Percentage off":
		text = f"{flt(option.discount_value):g}% off"
	else:
		text = f"{money_text(option.discount_value, currency)} off"
	if flt(option.minimum_order_amount) > 0:
		text += f" orders over {money_text(option.minimum_order_amount, currency)}"
	return text


def generate_code(prefix: str | None) -> str:
	prefix = (prefix or "RF").strip().upper()
	for _ in range(20):
		code = f"{prefix}-" + "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
		if not frappe.db.exists("Loyalty Reward", {"discount_code": code}):
			return code
	frappe.throw("Could not generate a unique discount code; try again.")


def shopify_end_of_day(date) -> str:
	"""ISO timestamp for the end of `date` in the store's (system) timezone."""
	return datetime.combine(getdate(date), time(23, 59, 59), ZoneInfo(get_system_timezone())).isoformat()


def redeem(customer: str, option: str, source: str = "Merchant") -> dict:
	"""
	Spend the customer's points on a reward: create its discount code in Shopify
	and return {code, reward_name, description, expires_on, points_cost, balance}.
	"""
	from retainflow.services import shopify_client

	settings = get_settings()
	if not cint(settings.redemption_enabled):
		frappe.throw("Redeeming points is turned off.")
	opt = find_option(option, settings)
	cost = cint(opt.points_cost)

	# lock the customer so two redemptions at once cannot spend the same points
	state = frappe.db.get_value(
		"Shopify Customer",
		customer,
		["name", "shopify_customer_id", "loyalty_points", "currency"],
		as_dict=True,
		for_update=True,
	)
	if not state:
		frappe.throw("Customer not found.")
	if cint(state.loyalty_points) < cost:
		frappe.throw(f"{opt.reward_name} needs {cost} points; the balance is {cint(state.loyalty_points)}.")

	currency = frappe.db.get_single_value("Shopify Settings", "currency") or state.currency
	expiry_days = cint(settings.reward_expiry_days)
	expires_on = add_days(nowdate(), expiry_days) if expiry_days > 0 else None
	code = generate_code(settings.reward_code_prefix)
	reward = frappe.get_doc(
		{
			"doctype": "Loyalty Reward",
			"shopify_customer": customer,
			"discount_code": code,
			"status": "Pending",
			"source": source,
			"reward_name": opt.reward_name,
			"points_cost": cost,
			"reward_type": opt.reward_type,
			"discount_value": flt(opt.discount_value),
			"minimum_order_amount": flt(opt.minimum_order_amount),
			"issued_on": now_datetime(),
			"expires_on": expires_on,
		}
	).insert(ignore_permissions=True)
	post_entry(
		customer, REDEMPTION, -cost, loyalty_reward=reward.name, remarks=f"Redeemed for {opt.reward_name}"
	)

	try:
		discount_id = shopify_client.create_customer_discount(
			customer_id=state.shopify_customer_id or customer,
			code=code,
			title=f"RetainFlow reward: {opt.reward_name} ({code})",
			reward_type=opt.reward_type,
			value=flt(opt.discount_value),
			minimum_order=flt(opt.minimum_order_amount),
			starts_at=datetime.now(UTC).isoformat(),
			ends_at=shopify_end_of_day(expires_on) if expires_on else None,
		)
	except Exception as e:
		frappe.log_error(
			title=f"RetainFlow reward code failed for {customer}", message=frappe.get_traceback()
		)
		reward.db_set({"status": "Failed", "error": str(e)[:1000]})
		post_entry(
			customer,
			REDEMPTION_REFUND,
			cost,
			loyalty_reward=reward.name,
			remarks="Code could not be created; points returned",
		)
		update_customer(customer, settings)
		# keep the failed reward and its refund even though the request errors
		frappe.db.commit()
		frappe.throw(
			"The discount code could not be created, so no points were spent. Please try again later."
		)

	reward.db_set({"status": "Issued", "shopify_discount_id": discount_id})
	update_customer(customer, settings)

	from retainflow.notifications import notify

	description = describe_option(opt, currency)
	notify(
		"reward_issued",
		customer,
		code=code,
		reward=opt.reward_name,
		description=description,
		expires_on=expires_on,
	)
	return {
		"code": code,
		"reward_name": opt.reward_name,
		"description": description,
		"expires_on": str(expires_on or ""),
		"points_cost": cost,
		"balance": cint(frappe.db.get_value("Shopify Customer", customer, "loyalty_points")),
	}


def active_codes(customer: str) -> list[dict]:
	return [
		{
			"code": r.discount_code,
			"reward_name": r.reward_name,
			"expires_on": str(r.expires_on or ""),
		}
		for r in frappe.get_all(
			"Loyalty Reward",
			filters={"shopify_customer": customer, "status": "Issued"},
			fields=["discount_code", "reward_name", "expires_on"],
			order_by="issued_on desc",
		)
	]


def refund_reward(reward, status: str, remarks: str):
	reward.db_set("status", status)
	post_entry(
		reward.shopify_customer,
		REDEMPTION_REFUND,
		cint(reward.points_cost),
		loyalty_reward=reward.name,
		remarks=remarks,
	)
	update_customer(reward.shopify_customer)


def cancel_reward(name: str):
	"""Merchant: deactivate an unused code in Shopify and return its points."""
	from retainflow.services import shopify_client

	reward = frappe.get_doc("Loyalty Reward", name)
	reward.check_permission("write")
	if reward.status != "Issued":
		frappe.throw(f"Only an issued, unused code can be cancelled (this one is {reward.status}).")
	if reward.shopify_discount_id:
		shopify_client.deactivate_discount(reward.shopify_discount_id)
	refund_reward(reward, "Cancelled", f"Code {reward.discount_code} cancelled; points returned")


def order_codes(order) -> set[str]:
	return {c.strip().upper() for c in (order.get("discount_codes") or "").split(",") if c.strip()}


def mark_codes_used(order):
	"""Mark the reward codes an order used (called whenever an order is saved)."""
	codes = order_codes(order)
	if not codes:
		return
	for name in frappe.get_all(
		"Loyalty Reward",
		filters={"discount_code": ("in", list(codes)), "status": ("in", ["Issued", "Expired"])},
		pluck="name",
	):
		reward = frappe.get_doc("Loyalty Reward", name)
		if reward.status == "Expired" and frappe.db.exists(
			"Loyalty Points Entry", {"loyalty_reward": name, "entry_type": REDEMPTION_REFUND}
		):
			# expired, refunded, and still used (late sync): take the refund back
			post_entry(
				reward.shopify_customer,
				REDEMPTION,
				-cint(reward.points_cost),
				loyalty_reward=name,
				remarks=f"Expired code {reward.discount_code} was used in {order.shopify_order_name}",
			)
		reward.db_set(
			{"status": "Used", "used_on": order.order_date or now_datetime(), "used_in_order": order.name}
		)
		update_customer(reward.shopify_customer)
		queue_shopify_push(reward.shopify_customer)


def expire_rewards(today=None) -> int:
	"""Daily: mark codes past their end date Expired, returning points if Loyalty Settings says so."""
	settings = get_settings()
	cutoff = add_days(getdate(today), -EXPIRY_GRACE_DAYS)
	expired = 0
	for name in frappe.get_all(
		"Loyalty Reward", filters={"status": "Issued", "expires_on": ("<", cutoff)}, pluck="name"
	):
		reward = frappe.get_doc("Loyalty Reward", name)
		if cint(settings.refund_points_on_expiry):
			refund_reward(reward, "Expired", f"Code {reward.discount_code} expired unused; points returned")
		else:
			reward.db_set("status", "Expired")
			queue_shopify_push(reward.shopify_customer)
		expired += 1
	return expired


@frappe.whitelist()
def issue_reward(customer: str, option: str) -> dict:
	"""Merchant: redeem a customer's points for them from the Shopify Customer form."""
	frappe.only_for("System Manager")
	return redeem(customer, option, source="Merchant")


@frappe.whitelist()
def adjust_points(customer: str, points: int, reason: str) -> dict:
	"""Merchant: add or deduct points by hand."""
	from retainflow import loyalty

	frappe.only_for("System Manager")
	loyalty.adjust_points(customer, cint(points), reason)
	return {"balance": cint(frappe.db.get_value("Shopify Customer", customer, "loyalty_points"))}


@frappe.whitelist()
def get_reward_choices(customer: str) -> dict:
	"""Reward options and the customer's balance, for the merchant's Issue Reward dialog."""
	frappe.only_for("System Manager")
	currency = frappe.db.get_single_value("Shopify Settings", "currency")
	return {
		"balance": cint(frappe.db.get_value("Shopify Customer", customer, "loyalty_points")),
		"enabled": cint(get_settings().redemption_enabled),
		"options": [
			{
				"name": r.name,
				"reward_name": r.reward_name,
				"points_cost": cint(r.points_cost),
				"description": describe_option(r, currency),
			}
			for r in get_reward_options()
		],
	}
