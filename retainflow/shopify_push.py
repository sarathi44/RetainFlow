"""
Write loyalty state back to Shopify.

For every Shopify Customer whose tier or points changed, a background job:
- keeps exactly one tier tag on the Shopify customer (the tier's `shopify_tag`
  from Tier Perks) and removes the tags of other tiers;
- sets the `retainflow.points` and `retainflow.tier` customer metafields.

What was last pushed is stored on Shopify Customer (`shopify_pushed_*`), so a
customer is only pushed when something changed. That also stops the loop where
our own write changes Shopify's `updated_at` and the next sync pulls the
customer back in.

Requires the `write_customers` scope on the Shopify app, and is off until
"Push Loyalty to Shopify" is enabled in Shopify Settings.
"""

import frappe
from frappe.utils import cint, now_datetime

from retainflow.loyalty import get_perks, get_tier_perk

METAFIELD_NAMESPACE = "retainflow"
TIER_TAG_PREFIX = "rf-tier-"
PUSH_FIELDS = [
	"name",
	"shopify_customer_id",
	"tags",
	"loyalty_tier",
	"loyalty_points",
	"shopify_pushed_tier",
	"shopify_pushed_points",
	"shopify_pushed_at",
]
# a change made while a push is running is picked up by re-checking afterwards
MAX_PUSH_ROUNDS = 3


def default_tier_tag(tier: str) -> str:
	return TIER_TAG_PREFIX + frappe.scrub(tier).replace("_", "-")


def tier_tag(tier: str | None, perks=None) -> str | None:
	if not tier:
		return None
	perk = get_tier_perk(tier, perks)
	return (perk.shopify_tag if perk and perk.shopify_tag else None) or default_tier_tag(tier)


def is_enabled() -> bool:
	return bool(cint(frappe.db.get_single_value("Shopify Settings", "push_loyalty_to_shopify")))


def needs_push(customer) -> bool:
	return (
		not customer.shopify_pushed_at
		or (customer.loyalty_tier or "") != (customer.shopify_pushed_tier or "")
		or cint(customer.loyalty_points) != cint(customer.shopify_pushed_points)
	)


def get_push_state(customer: str):
	return frappe.db.get_value("Shopify Customer", customer, PUSH_FIELDS, as_dict=True)


def _pending() -> set:
	"""Customers already queued in the current transaction."""
	if getattr(frappe.local, "retainflow_push_pending", None) is None:
		frappe.local.retainflow_push_pending = set()

		def clear():
			frappe.local.retainflow_push_pending = None

		frappe.db.after_commit.add(clear)
		frappe.db.after_rollback.add(clear)
	return frappe.local.retainflow_push_pending


def queue_customer_push(customer: str):
	"""Queue a push for the customer, after commit, when their loyalty state changed."""
	if not customer or not is_enabled():
		return
	pending = _pending()
	if customer in pending:
		return
	state = get_push_state(customer)
	if not state or not needs_push(state):
		return

	pending.add(customer)
	frappe.enqueue(
		"retainflow.shopify_push.push_customer",
		queue="short",
		customer=customer,
		job_id=f"retainflow:push_customer:{customer}",
		deduplicate=True,
		enqueue_after_commit=True,
	)


def push_customer(customer: str) -> bool:
	"""Background job: push one customer's tier tag and metafields. Returns True on success."""
	if not is_enabled():
		return False

	for _ in range(MAX_PUSH_ROUNDS):
		state = get_push_state(customer)
		if not state or not needs_push(state):
			return True
		try:
			write_customer(state)
		except Exception as e:
			frappe.log_error(
				title=f"Shopify loyalty push failed for {customer}", message=frappe.get_traceback()
			)
			frappe.db.set_value(
				"Shopify Customer", customer, "shopify_push_error", str(e)[:1000], update_modified=False
			)
			frappe.db.commit()
			return False

		frappe.db.set_value(
			"Shopify Customer",
			customer,
			{
				"shopify_pushed_tier": state.loyalty_tier or "",
				"shopify_pushed_points": cint(state.loyalty_points),
				"shopify_pushed_at": now_datetime(),
				"shopify_push_error": "",
			},
			update_modified=False,
		)
		frappe.db.commit()
	return True


def write_customer(state):
	"""Make the Shopify customer's tier tag and metafields match `state`."""
	from retainflow.services import shopify_client

	gid = shopify_client.customer_gid(state.shopify_customer_id or state.name)
	perks = get_perks()
	wanted = tier_tag(state.loyalty_tier, perks)

	# every tag that marks a tier: current program tiers, the last one we pushed,
	# and any rf-tier-* tag the customer carries (e.g. from a tier since removed)
	tier_tags = {p.shopify_tag for p in perks.perks if p.shopify_tag}
	if state.shopify_pushed_tier:
		tier_tags.add(tier_tag(state.shopify_pushed_tier, perks))
	tier_tags |= {t.strip() for t in (state.tags or "").split(",") if t.strip().startswith(TIER_TAG_PREFIX)}

	shopify_client.remove_tags(gid, sorted(tier_tags - {wanted}))
	if wanted:
		shopify_client.add_tags(gid, [wanted])

	metafields = {"points": ("number_integer", str(cint(state.loyalty_points)))}
	if state.loyalty_tier:
		metafields["tier"] = ("single_line_text_field", state.loyalty_tier)
	else:
		shopify_client.delete_metafields(gid, METAFIELD_NAMESPACE, ["tier"])
	shopify_client.set_metafields(gid, METAFIELD_NAMESPACE, metafields)


def push_all_customers(force: bool = False) -> dict:
	"""Push every customer whose state changed (all of them with force=True)."""
	if force:
		frappe.db.sql("update `tabShopify Customer` set shopify_pushed_at = null")
		frappe.db.commit()

	pushed = failed = 0
	for customer in frappe.get_all("Shopify Customer", pluck="name"):
		state = get_push_state(customer)
		if not needs_push(state):
			continue
		if push_customer(customer):
			pushed += 1
		else:
			failed += 1
	return {"pushed": pushed, "failed": failed}


def queue_push_all(force: bool = False):
	frappe.enqueue(
		"retainflow.shopify_push.push_all_customers",
		queue="long",
		timeout=3600,
		force=force,
		job_id="retainflow:push_all_customers",
		deduplicate=True,
	)
