"""
RetainFlow loyalty engine.

Every change to a customer's points is a row in Loyalty Points Entry:

- Earn: once per eligible order, at the rate in force when the order is
  evaluated, times the multiplier of the customer's tier at that moment.
- Order Adjustment: when an order that earned is refunded, cancelled or edited,
  the difference to what it should earn now (at its original rate and
  multiplier); amount and points both follow, so spend and tier follow too.
- Redemption / Redemption Refund: points spent on a reward code, and returned
  when that code is cancelled, fails or expires unused.
- Birthday Bonus and Manual Adjustment.

A customer's balance, totals and tier are derived from that ledger and stored on
Shopify Customer. Redemptions lower the balance but never the tier.

Tiers move up immediately when the threshold is met within the window of the
requalification rule (Tier Perks). They only move down in the scheduled tier
review: never under "Lifetime", on 1 January under "Calendar year", and after
the grace period under "Rolling 12 months".
"""

import math

import frappe
from frappe.utils import (
	add_days,
	add_months,
	add_to_date,
	cint,
	flt,
	get_datetime,
	get_first_day,
	getdate,
	now_datetime,
)

HISTORICAL_AFTER_START_ONLY = "Only orders after the program start date"
TIER_BASIS_POINTS = "Cumulative earned points"

RULE_ROLLING = "Rolling 12 months"
RULE_CALENDAR = "Calendar year"
RULE_LIFETIME = "Lifetime"

EARN = "Earn"
ORDER_ADJUSTMENT = "Order Adjustment"
REDEMPTION = "Redemption"
REDEMPTION_REFUND = "Redemption Refund"
BIRTHDAY_BONUS = "Birthday Bonus"
MANUAL_ADJUSTMENT = "Manual Adjustment"
ORDER_TYPES = (EARN, ORDER_ADJUSTMENT)
# count towards lifetime earned points and a points-based tier; redemptions do not
EARNED_TYPES = (EARN, ORDER_ADJUSTMENT, BIRTHDAY_BONUS, MANUAL_ADJUSTMENT)
REDEMPTION_TYPES = (REDEMPTION, REDEMPTION_REFUND)
EARNING_STATUSES = ("paid", "partially_refunded")
# only orders this recent trigger a "points earned" email (not imports or back-fills)
NOTIFY_ORDERS_WITHIN_DAYS = 3


def get_settings():
	return frappe.get_cached_doc("Loyalty Settings")


def get_tiers(settings=None) -> list:
	"""Tiers ordered by threshold, lowest (entry tier) first."""
	settings = settings or get_settings()
	return sorted(settings.tiers, key=lambda t: flt(t.threshold))


def is_vip_tier(tier_name: str | None, settings=None) -> bool:
	return any(t.tier_name == tier_name and cint(t.is_vip) for t in get_tiers(settings))


def get_perks():
	return frappe.get_cached_doc("Tier Perks")


def get_tier_perk(tier_name: str | None, perks=None):
	perks = perks or get_perks()
	return next((p for p in perks.perks if p.tier == tier_name), None)


def get_multiplier(tier_name: str | None, perks=None) -> float:
	perk = get_tier_perk(tier_name, perks)
	return flt(perk.points_multiplier) if perk and flt(perk.points_multiplier) > 0 else 1.0


def get_tier_benefit(tier_name: str | None, settings=None) -> str:
	return next((t.benefit or "" for t in get_tiers(settings) if t.tier_name == tier_name), "")


def eligible_amount(order) -> float:
	"""Merchandise minus discounts; shipping, tax, duties and tips are excluded."""
	return max(flt(order.subtotal_price), 0.0)


def order_counts(order) -> bool:
	"""Paid (or partly refunded) and not cancelled: the order's eligible amount counts."""
	return order.financial_status in EARNING_STATUSES and order.order_status != "cancelled"


def is_eligible(order, settings) -> bool:
	if not cint(settings.earning_enabled):
		return False
	if not order.shopify_customer:
		return False  # guest orders do not earn
	if not order_counts(order):
		return False
	if (
		settings.historical_orders == HISTORICAL_AFTER_START_ONLY
		and settings.effective_from
		and get_datetime(order.order_date) < get_datetime(settings.effective_from)
	):
		return False
	return True


def post_entry(customer: str, entry_type: str, points: int, **values) -> str:
	"""Insert one ledger row and return its name."""
	doc = frappe.get_doc(
		{
			"doctype": "Loyalty Points Entry",
			"shopify_customer": customer,
			"entry_type": entry_type,
			"posting_date": values.pop("posting_date", None) or now_datetime(),
			"points": cint(points),
			**values,
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def award_points(order, settings=None) -> bool:
	"""Post the Earn entry for an order once. Returns True when a new entry was created."""
	settings = settings or get_settings()
	if frappe.db.exists("Loyalty Points Entry", {"shopify_order": order.name, "entry_type": EARN}):
		return False
	if not is_eligible(order, settings):
		return False

	amount = eligible_amount(order)
	rate = flt(settings.points_per_unit)
	tier = frappe.db.get_value("Shopify Customer", order.shopify_customer, "loyalty_tier")
	multiplier = get_multiplier(tier)
	post_entry(
		order.shopify_customer,
		EARN,
		math.floor(amount * rate * multiplier + 1e-9),
		shopify_order=order.name,
		posting_date=order.order_date,
		eligible_amount=amount,
		currency=order.currency,
		rate=rate,
		multiplier=multiplier,
	)
	return True


def adjustment_reason(order) -> str:
	if order.order_status == "cancelled":
		return "Order cancelled"
	if order.financial_status in ("refunded", "voided"):
		return "Order refunded"
	if order.financial_status == "partially_refunded":
		return "Order partly refunded"
	if order.financial_status not in EARNING_STATUSES:
		return f"Order no longer paid ({order.financial_status})"
	return "Order changed"


def reconcile_order(order) -> bool:
	"""
	Bring an order that already earned in line with what it should earn now
	(refunds, cancellations, edits) by posting an Order Adjustment for the
	difference, at the order's original rate and multiplier. Returns True when
	an entry was posted.
	"""
	earn = frappe.db.get_value(
		"Loyalty Points Entry",
		{"shopify_order": order.name, "entry_type": EARN},
		["shopify_customer", "rate", "multiplier", "currency"],
		as_dict=True,
	)
	if not earn:
		return False

	target_amount = eligible_amount(order) if order_counts(order) else 0.0
	target_points = math.floor(target_amount * flt(earn.rate) * (flt(earn.multiplier) or 1) + 1e-9)
	net_amount, net_points = frappe.db.sql(
		"""select coalesce(sum(eligible_amount), 0), coalesce(sum(points), 0)
		from `tabLoyalty Points Entry` where shopify_order = %s and entry_type in %s""",
		(order.name, ORDER_TYPES),
	)[0]

	if abs(flt(net_amount) - target_amount) < 0.005 and cint(net_points) == target_points:
		return False

	post_entry(
		earn.shopify_customer,
		ORDER_ADJUSTMENT,
		target_points - cint(net_points),
		shopify_order=order.name,
		eligible_amount=target_amount - flt(net_amount),
		currency=earn.currency or order.currency,
		rate=earn.rate,
		multiplier=earn.multiplier,
		remarks=adjustment_reason(order),
	)
	return True


def adjust_points(customer: str, points: int, reason: str) -> str:
	"""Merchant's manual correction or goodwill points (negative to deduct)."""
	if not cint(points):
		frappe.throw("Enter a number of points other than zero.")
	if not (reason or "").strip():
		frappe.throw("Enter a reason; the customer may see it in their points history.")
	name = post_entry(customer, MANUAL_ADJUSTMENT, cint(points), remarks=reason.strip())
	update_customer(customer)
	update_tier_members()
	return name


def earned_tier_index(value: float, tiers: list) -> int:
	"""Index of the highest tier whose threshold `value` meets."""
	earned = 0
	for i, tier in enumerate(tiers):
		if value >= flt(tier.threshold):
			earned = i
	return earned


def pick_tier(value: float, current_tier: str | None, settings=None) -> str | None:
	"""Highest tier whose threshold is met, never below the customer's current tier."""
	tiers = get_tiers(settings)
	if not tiers:
		return None

	rank = {t.tier_name: i for i, t in enumerate(tiers)}
	earned = earned_tier_index(value, tiers)

	# moving down only happens in the tier review; a tier removed from the program no longer holds
	if current_tier in rank and rank[current_tier] > earned:
		earned = rank[current_tier]
	return tiers[earned].tier_name


def qualifying_window(rule: str, today=None, for_review: bool = False) -> tuple:
	"""
	(start, end) dates of the ledger counted towards a tier. For upgrades it is the
	window up to now; for the review under "Calendar year" it is the year just ended.
	"""
	today = getdate(today)
	if rule == RULE_ROLLING:
		return add_months(today, -12), None
	if rule == RULE_CALENDAR:
		this_year = today.replace(month=1, day=1)
		if for_review:
			return this_year.replace(year=this_year.year - 1), this_year
		return this_year, None
	return None, None


def tier_basis_value(customer: str, settings, start=None, end=None) -> float:
	"""Eligible spend or earned points in the ledger between start (incl.) and end (excl.)."""
	column = "points" if settings.tier_basis == TIER_BASIS_POINTS else "eligible_amount"
	conditions = ["shopify_customer = %(customer)s", "entry_type in %(types)s"]
	values = {"customer": customer, "types": EARNED_TYPES}
	if start:
		conditions.append("posting_date >= %(start)s")
		values["start"] = start
	if end:
		conditions.append("posting_date < %(end)s")
		values["end"] = end
	return flt(
		frappe.db.sql(
			f"select coalesce(sum({column}), 0) from `tabLoyalty Points Entry` where {' and '.join(conditions)}",
			values,
		)[0][0]
	)


def update_customer(customer: str, settings=None):
	"""Refresh a customer's stored loyalty totals and tier from the ledger."""
	settings = settings or get_settings()
	totals = frappe.db.sql(
		"""
		select coalesce(sum(eligible_amount), 0) as spend,
			coalesce(sum(points), 0) as balance,
			coalesce(sum(case when entry_type in %(earned)s then points else 0 end), 0) as earned,
			coalesce(sum(case when entry_type in %(redeemed)s then -points else 0 end), 0) as redeemed,
			max(case when entry_type = %(earn)s then posting_date end) as last_order
		from `tabLoyalty Points Entry`
		where shopify_customer = %(customer)s
		""",
		{"customer": customer, "earned": EARNED_TYPES, "redeemed": REDEMPTION_TYPES, "earn": EARN},
		as_dict=True,
	)[0]
	# orders still counting after refunds and cancellations
	orders = frappe.db.sql(
		"""select count(*) from (
			select shopify_order from `tabLoyalty Points Entry`
			where shopify_customer = %s and entry_type in %s
			group by shopify_order having sum(eligible_amount) > 0
		) t""",
		(customer, ORDER_TYPES),
	)[0][0]

	start, end = qualifying_window(get_perks().requalification_rule)
	basis_value = tier_basis_value(customer, settings, start, end)
	current = frappe.db.get_value(
		"Shopify Customer", customer, ["loyalty_tier", "tier_downgrade_to"], as_dict=True
	)
	tier = pick_tier(basis_value, current.loyalty_tier, settings)

	values = {
		"eligible_orders": cint(orders),
		"eligible_spend": flt(totals.spend),
		"loyalty_points": cint(totals.balance),
		"points_earned": cint(totals.earned),
		"points_redeemed": cint(totals.redeemed),
		"last_eligible_order": totals.last_order,
		"loyalty_tier": tier,
	}
	# requalified for their tier before a pending downgrade took effect
	tiers = get_tiers(settings)
	if (
		current.tier_downgrade_to
		and tiers
		and earned_tier_index(basis_value, tiers) >= tier_rank(tier, settings)
	):
		values.update(tier_downgrade_to=None, tier_downgrade_due=None)

	frappe.db.set_value("Shopify Customer", customer, values, update_modified=False)
	queue_shopify_push(customer)

	if current.loyalty_tier and tier_rank(tier, settings) > tier_rank(current.loyalty_tier, settings):
		from retainflow.notifications import notify

		notify("tier_upgrade", customer, old_tier=current.loyalty_tier, new_tier=tier)


def queue_shopify_push(customer: str):
	"""Send the customer's new tier and points to Shopify (when write-back is enabled)."""
	from retainflow.shopify_push import queue_customer_push

	queue_customer_push(customer)


def tier_rank(tier_name: str | None, settings=None) -> int:
	return next((i for i, t in enumerate(get_tiers(settings)) if t.tier_name == tier_name), -1)


def update_tier_members(settings=None):
	"""Write the member count of every tier into Loyalty Settings."""
	settings = settings or get_settings()
	counts = dict(
		frappe.db.sql(
			"""select loyalty_tier, count(*) from `tabShopify Customer`
			where coalesce(loyalty_tier, '') != '' group by loyalty_tier"""
		)
	)
	for tier in settings.tiers:
		frappe.db.set_value(
			"Loyalty Tier", tier.name, "members", cint(counts.get(tier.tier_name)), update_modified=False
		)
	frappe.clear_document_cache("Loyalty Settings", "Loyalty Settings")


def process_order(order):
	"""
	Called when a Shopify Order is saved: mark reward codes it used, award its
	points (or adjust them after a refund or cancellation) and refresh its customer.
	"""
	from retainflow.rewards import mark_codes_used

	mark_codes_used(order)
	if not order.shopify_customer:
		return
	settings = get_settings()
	earned = award_points(order, settings)
	adjusted = reconcile_order(order)
	update_customer(order.shopify_customer, settings)
	update_tier_members(settings)

	if earned and get_datetime(order.order_date or now_datetime()) >= add_to_date(
		now_datetime(), days=-NOTIFY_ORDERS_WITHIN_DAYS
	):
		from retainflow.notifications import notify

		points = frappe.db.get_value(
			"Loyalty Points Entry", {"shopify_order": order.name, "entry_type": EARN}, "points"
		)
		notify("points_earned", order.shopify_customer, points=cint(points), order=order.shopify_order_name)
	return earned or adjusted


def link_orders_to_customer(customer_id: str):
	"""Attach orders synced before their customer existed, then evaluate them."""
	orders = frappe.get_all(
		"Shopify Order",
		filters={"shopify_customer_id": customer_id, "shopify_customer": ("is", "not set")},
		pluck="name",
		order_by="order_date asc",
	)
	for name in orders:
		frappe.db.set_value("Shopify Order", name, "shopify_customer", customer_id, update_modified=False)

	settings = get_settings()
	with muted_notifications():
		for name in orders:
			# refresh after each order so a mid-history upgrade applies its multiplier to later orders
			order = frappe.get_doc("Shopify Order", name)
			award_points(order, settings)
			reconcile_order(order)
			update_customer(customer_id, settings)
		update_customer(customer_id, settings)
	update_tier_members(settings)


class muted_notifications:
	"""No customer emails inside this block (imports, back-fills, recalculations)."""

	def __enter__(self):
		self.previous = frappe.flags.retainflow_mute_notifications
		frappe.flags.retainflow_mute_notifications = True

	def __exit__(self, *exc):
		frappe.flags.retainflow_mute_notifications = self.previous


def recalculate_all():
	"""Award any missing points and refresh every customer (e.g. after a settings change)."""
	frappe.clear_document_cache("Loyalty Settings", "Loyalty Settings")
	settings = get_settings()

	with muted_notifications():
		for name in frappe.get_all(
			"Shopify Order",
			filters={"shopify_customer": ("is", "set")},
			pluck="name",
			order_by="order_date asc",
		):
			order = frappe.get_doc("Shopify Order", name)
			if award_points(order, settings) | reconcile_order(order):
				update_customer(order.shopify_customer, settings)

		for customer in frappe.get_all("Shopify Customer", pluck="name"):
			update_customer(customer, settings)

	update_tier_members(settings)


# --- Tier review (requalification) ---


def next_review_date(rule: str, today=None):
	today = getdate(today)
	if rule == RULE_ROLLING:
		return add_months(get_first_day(today), 1)
	if rule == RULE_CALENDAR:
		return today.replace(year=today.year + 1, month=1, day=1)
	return None


def review_targets(rule: str, today=None) -> dict:
	"""{customer: tier they would move down to} if the review ran today."""
	settings = get_settings()
	tiers = get_tiers(settings)
	if rule == RULE_LIFETIME or not tiers:
		return {}

	start, end = qualifying_window(rule, today, for_review=True)
	targets = {}
	for c in frappe.get_all(
		"Shopify Customer", filters={"loyalty_tier": ("is", "set")}, fields=["name", "loyalty_tier"]
	):
		earned = earned_tier_index(tier_basis_value(c.name, settings, start, end), tiers)
		if earned < tier_rank(c.loyalty_tier, settings):
			targets[c.name] = tiers[earned].tier_name
	return targets


def run_tier_review(today=None):
	"""
	Daily: on review day, demote (Calendar year) or schedule a demotion after the
	grace period (Rolling 12 months); every day, apply demotions that are due.
	"""
	today = getdate(today)
	perks = get_perks()
	rule = perks.requalification_rule

	if rule == RULE_LIFETIME:
		frappe.db.sql(
			"""update `tabShopify Customer` set tier_downgrade_to = null, tier_downgrade_due = null
			where tier_downgrade_to is not null"""
		)
		return

	is_review_day = today.day == 1 and (rule == RULE_ROLLING or today.month == 1)
	if is_review_day:
		targets = review_targets(rule, today)
		grace = cint(perks.grace_period_days) if rule == RULE_ROLLING else 0
		for customer, target in targets.items():
			if grace:
				if not frappe.db.get_value("Shopify Customer", customer, "tier_downgrade_to"):
					due = add_days(today, grace)
					frappe.db.set_value(
						"Shopify Customer",
						customer,
						{"tier_downgrade_to": target, "tier_downgrade_due": due},
						update_modified=False,
					)
					queue_shopify_push(customer)

					from retainflow.notifications import notify

					notify("downgrade_warning", customer, new_tier=target, due=due)
			else:
				demote(customer, target)

	# grace period over: demote only if still short at the end of it
	targets = None
	for c in frappe.get_all(
		"Shopify Customer",
		filters={"tier_downgrade_due": ("<=", today), "tier_downgrade_to": ("is", "set")},
		pluck="name",
	):
		targets = targets if targets is not None else review_targets(rule, today)
		if c in targets:
			demote(c, targets[c])
		else:
			frappe.db.set_value(
				"Shopify Customer",
				c,
				{"tier_downgrade_to": None, "tier_downgrade_due": None},
				update_modified=False,
			)

	update_tier_members()


def demote(customer: str, tier: str):
	frappe.db.set_value(
		"Shopify Customer",
		customer,
		{"loyalty_tier": tier, "tier_downgrade_to": None, "tier_downgrade_due": None},
		update_modified=False,
	)
	queue_shopify_push(customer)


# --- "Almost there" nudge ---


def get_nudges(gap: float, customer: str | None = None) -> list[dict]:
	"""Customers within `gap` of the next tier above their current one, closest first."""
	settings = get_settings()
	tiers = get_tiers(settings)
	start, end = qualifying_window(get_perks().requalification_rule)
	filters = {"name": customer} if customer else {}

	nudges = []
	for c in frappe.get_all(
		"Shopify Customer", filters=filters, fields=["name", "customer_name", "loyalty_tier"]
	):
		rank = tier_rank(c.loyalty_tier, settings)
		if rank + 1 >= len(tiers):
			continue
		next_tier = tiers[rank + 1]
		remaining = flt(next_tier.threshold) - tier_basis_value(c.name, settings, start, end)
		if 0 < remaining <= flt(gap):
			nudges.append(
				{
					"customer": c.name,
					"customer_name": c.customer_name,
					"next_tier": next_tier.tier_name,
					"gap": remaining,
					"basis": "points" if settings.tier_basis == TIER_BASIS_POINTS else "spend",
				}
			)
	return sorted(nudges, key=lambda n: n["gap"])


@frappe.whitelist()
def get_tier_perks_overview(rule: str | None = None, gap: float | None = None) -> dict:
	"""Review preview and nudge list for the Tier Perks form (uses unsaved form values)."""
	frappe.only_for("System Manager")
	perks = get_perks()
	rule = rule or perks.requalification_rule
	gap = perks.nudge_gap if gap is None else flt(gap)
	review = next_review_date(rule)
	return {
		"next_review": str(review) if review else None,
		"moving_down": len(review_targets(rule, review)) if review else 0,
		"nudges": get_nudges(gap),
		"currency": frappe.db.get_single_value("Shopify Settings", "currency") or "INR",
	}


def next_tier_progress(customer: str, current_tier: str | None, settings=None) -> dict:
	"""Next tier above the customer's and how far they are from it (for the storefront)."""
	settings = settings or get_settings()
	tiers = get_tiers(settings)
	rank = tier_rank(current_tier, settings)
	start, end = qualifying_window(get_perks().requalification_rule)
	value = tier_basis_value(customer, settings, start, end)
	basis = "points" if settings.tier_basis == TIER_BASIS_POINTS else "spend"
	if rank + 1 >= len(tiers):
		return {"next_tier": None, "remaining": 0, "progress_pct": 100, "basis": basis, "value": value}

	floor_value = flt(tiers[rank].threshold) if rank >= 0 else 0.0
	target = flt(tiers[rank + 1].threshold)
	span = max(target - floor_value, 1e-9)
	return {
		"next_tier": tiers[rank + 1].tier_name,
		"remaining": max(target - value, 0),
		"progress_pct": max(0, min(100, round((value - floor_value) / span * 100))),
		"basis": basis,
		"value": value,
	}


# --- Birthday bonus ---


def is_birthday(birthday, today) -> bool:
	"""29 February birthdays are celebrated on 28 February in other years."""
	birthday, today = getdate(birthday), getdate(today)
	if (birthday.month, birthday.day) == (today.month, today.day):
		return True
	leap = today.year % 4 == 0 and (today.year % 100 != 0 or today.year % 400 == 0)
	return (birthday.month, birthday.day) == (2, 29) and not leap and (today.month, today.day) == (2, 28)


def award_birthday_bonuses(today=None) -> int:
	"""Daily: post the tier's birthday bonus to every customer whose birthday it is, once a year."""
	today = getdate(today)
	perks = get_perks()
	settings = get_settings()
	given = 0
	for c in frappe.get_all(
		"Shopify Customer",
		filters={"birthday": ("is", "set")},
		fields=["name", "birthday", "loyalty_tier", "last_birthday_bonus_year"],
	):
		if cint(c.last_birthday_bonus_year) >= today.year or not is_birthday(c.birthday, today):
			continue
		perk = get_tier_perk(c.loyalty_tier, perks)
		bonus = cint(perk.birthday_bonus) if perk else 0
		if bonus <= 0:
			continue
		post_entry(c.name, BIRTHDAY_BONUS, bonus, remarks=f"Happy birthday {today.year}!")
		frappe.db.set_value(
			"Shopify Customer", c.name, "last_birthday_bonus_year", today.year, update_modified=False
		)
		update_customer(c.name, settings)
		from retainflow.notifications import notify

		notify("birthday_bonus", c.name, points=bonus)
		given += 1
	if given:
		update_tier_members(settings)
	return given


def set_birthday(customer: str, birthday, allow_change: bool = False):
	"""Store a customer's birthday. Shoppers may set it once; you can always change it."""
	birthday = getdate(birthday)
	if birthday > getdate() or birthday.year < 1900:
		frappe.throw("Please enter a valid birthday.")
	current = frappe.db.get_value("Shopify Customer", customer, "birthday")
	if current and not allow_change:
		frappe.throw("Your birthday is already saved. Contact the store to change it.")
	frappe.db.set_value("Shopify Customer", customer, "birthday", birthday, update_modified=False)
	queue_shopify_push(customer)


# --- "Almost there" emails ---


def send_nudges() -> int:
	"""Daily: email customers who came within the nudge gap of their next tier (once per tier)."""
	from retainflow.notifications import notify

	sent = 0
	for n in get_nudges(get_perks().nudge_gap):
		notified, accepts = frappe.db.get_value(
			"Shopify Customer", n["customer"], ["nudge_notified_tier", "accepts_marketing"]
		)
		if notified == n["next_tier"] or not cint(accepts):
			continue
		if notify("nudge", n["customer"], new_tier=n["next_tier"], gap=n["gap"], basis=n["basis"]):
			frappe.db.set_value(
				"Shopify Customer",
				n["customer"],
				"nudge_notified_tier",
				n["next_tier"],
				update_modified=False,
			)
			sent += 1
	return sent
