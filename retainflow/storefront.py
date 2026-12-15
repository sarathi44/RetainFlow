"""
Storefront endpoint, reached only through the Shopify App Proxy.

Shoppers never log into Frappe. The theme section calls
`/apps/retainflow?action=...` on the shop's own domain; Shopify forwards the
request here with `logged_in_customer_id` and an HMAC `signature` made with
the app's client secret, so the customer id can be trusted.

Configure the App Proxy in the Shopify app: subpath prefix `apps`, subpath
`retainflow`, proxy URL `<Public Site URL>/api/method/retainflow.storefront.proxy`.

Actions: summary (GET), redeem (POST, option=<reward id>), birthday (POST, date=YYYY-MM-DD).
"""

import hashlib
import hmac
import time

import frappe
from frappe.utils import cint

from retainflow.loyalty import set_birthday
from retainflow.rewards import redeem
from retainflow.shopify_api import get_configured_credentials
from retainflow.shopify_push import PUSH_FIELDS, build_summary

# Shopify signs the request time; refuse signed URLs older than this
MAX_SIGNATURE_AGE_SECONDS = 15 * 60
HISTORY_LENGTH = 10


def proxy_message(params: dict) -> str:
	"""Shopify's App Proxy signing string: sorted key=value pairs, no separators."""
	parts = []
	for key in sorted(params):
		value = params[key]
		if isinstance(value, list | tuple):
			value = ",".join(value)
		parts.append(f"{key}={value}")
	return "".join(parts)


def verify_signature(params: dict, secret: str) -> bool:
	params = dict(params)
	signature = params.pop("signature", None)
	if isinstance(signature, list | tuple):
		signature = signature[0] if signature else None
	if not signature or not secret:
		return False
	expected = hmac.new(secret.encode(), proxy_message(params).encode(), hashlib.sha256).hexdigest()
	return hmac.compare_digest(expected, signature)


def signed_params() -> dict:
	"""The query parameters Shopify signed (POST bodies are not signed)."""
	return frappe.request.args.to_dict(flat=False)


def first(params: dict, key: str) -> str:
	value = params.get(key)
	if isinstance(value, list | tuple):
		value = value[0] if value else ""
	return value or ""


def ensure_customer(customer_id: str) -> str:
	"""The Shopify Customer for a logged-in shopper, fetched from Shopify if not synced yet."""
	if not frappe.db.exists("Shopify Customer", customer_id):
		from retainflow.shopify_api import sync_customer_by_id

		if not sync_customer_by_id(customer_id):
			frappe.throw("We could not find your account. Please try again in a few minutes.")
		frappe.db.commit()
	return customer_id


def history(customer: str) -> list[dict]:
	labels = {
		"Earn": "Earned",
		"Order Adjustment": "Order change",
		"Redemption": "Redeemed",
		"Redemption Refund": "Returned",
		"Birthday Bonus": "Birthday bonus",
		"Manual Adjustment": "Adjustment",
	}
	return [
		{
			"date": str(e.posting_date.date()) if e.posting_date else "",
			"type": labels.get(e.entry_type, e.entry_type),
			"points": cint(e.points),
			"detail": e.order_name or e.remarks or "",
		}
		for e in frappe.get_all(
			"Loyalty Points Entry",
			filters={"shopify_customer": customer},
			fields=[
				"posting_date",
				"entry_type",
				"points",
				"remarks",
				"shopify_order.shopify_order_name as order_name",
			],
			order_by="posting_date desc, creation desc",
			limit=HISTORY_LENGTH,
		)
	]


def customer_summary(customer: str) -> dict:
	state = frappe.db.get_value("Shopify Customer", customer, PUSH_FIELDS, as_dict=True)
	return {**build_summary(state), "history": history(customer)}


@frappe.whitelist(allow_guest=True, methods=["GET", "POST"])
def proxy(**kwargs):
	if not cint(frappe.db.get_single_value("Shopify Settings", "enable_storefront_proxy")):
		return {"ok": False, "error": "Rewards are not available right now."}

	params = signed_params()
	if not verify_signature(params, get_configured_credentials()[2]):
		frappe.throw("Invalid App Proxy signature.", frappe.PermissionError)
	if abs(time.time() - cint(first(params, "timestamp"))) > MAX_SIGNATURE_AGE_SECONDS:
		frappe.throw("Expired App Proxy request.", frappe.PermissionError)

	customer_id = first(params, "logged_in_customer_id")
	if not customer_id:
		return {"ok": True, "logged_in": False}

	action = frappe.form_dict.get("action") or "summary"
	is_post = frappe.request.method == "POST"
	try:
		customer = ensure_customer(customer_id)
		result = {}
		if action == "redeem" and is_post:
			result["reward"] = redeem(customer, frappe.form_dict.get("option") or "", source="Storefront")
		elif action == "birthday" and is_post:
			set_birthday(customer, frappe.form_dict.get("date"))
		elif action != "summary":
			return {"ok": False, "error": "Unknown request."}
		if is_post:
			frappe.db.commit()
		return {"ok": True, "logged_in": True, **result, "summary": customer_summary(customer)}
	except frappe.ValidationError as e:
		frappe.db.rollback()
		frappe.clear_messages()
		return {"ok": False, "logged_in": True, "error": str(e)}
