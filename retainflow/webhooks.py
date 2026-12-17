"""
Real-time updates from Shopify.

Shopify Settings > Register Webhooks subscribes the app to order, refund and
customer events, delivered to `<Public Site URL>/api/method/retainflow.webhooks.receive`.
Each delivery is checked against its HMAC (the app's client secret) and
processed in a background job, so points and tiers update within seconds of a
purchase, refund or cancellation. The scheduled sync keeps running as a safety
net for missed deliveries.
"""

import base64
import hashlib
import hmac
import json

import frappe
from frappe.utils import now_datetime

from retainflow.shopify_api import get_configured_credentials

TOPICS = (
	"ORDERS_CREATE",
	"ORDERS_UPDATED",
	"ORDERS_CANCELLED",
	"REFUNDS_CREATE",
	"CUSTOMERS_CREATE",
	"CUSTOMERS_UPDATE",
)
CALLBACK_PATH = "/api/method/retainflow.webhooks.receive"


def verify_hmac(raw_body: bytes, header: str | None, secret: str) -> bool:
	if not header or not secret:
		return False
	digest = base64.b64encode(hmac.new(secret.encode(), raw_body, hashlib.sha256).digest()).decode()
	return hmac.compare_digest(digest, header)


@frappe.whitelist(allow_guest=True, methods=["POST"])
def receive(**kwargs):
	raw = frappe.request.get_data()
	if not verify_hmac(
		raw, frappe.get_request_header("X-Shopify-Hmac-Sha256"), get_configured_credentials()[2]
	):
		frappe.throw("Invalid webhook signature.", frappe.PermissionError)

	topic = frappe.get_request_header("X-Shopify-Topic") or ""
	webhook_id = frappe.get_request_header("X-Shopify-Webhook-Id") or frappe.generate_hash(length=12)
	frappe.enqueue(
		"retainflow.webhooks.process",
		queue="short",
		topic=topic,
		payload=json.loads(raw or b"{}"),
		job_id=f"retainflow:webhook:{webhook_id}",
		deduplicate=True,
	)
	return {"ok": True}


def process(topic: str, payload: dict):
	"""Background job: apply one webhook delivery."""
	from retainflow.shopify_api import (
		sync_customer_by_id,
		sync_order_by_id,
		sync_single_customer,
		sync_single_order,
	)

	shop_url = get_configured_credentials()[0]
	try:
		if topic.startswith("orders/"):
			customer_id = str((payload.get("customer") or {}).get("id") or "")
			if customer_id and not frappe.db.exists("Shopify Customer", customer_id):
				sync_customer_by_id(customer_id)
			sync_single_order(payload, shop_url)
		elif topic == "refunds/create":
			# the refund payload is partial; re-read the whole order
			sync_order_by_id(str(payload.get("order_id")))
		elif topic.startswith("customers/"):
			sync_single_customer(payload, shop_url)
		frappe.db.commit()
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title=f"Shopify webhook {topic} failed", message=frappe.get_traceback())
		raise


def callback_url(public_site_url: str) -> str:
	url = (public_site_url or "").strip().rstrip("/")
	if not url.startswith("https://"):
		frappe.throw("Public Site URL must start with https:// (Shopify only delivers to HTTPS).")
	return url + CALLBACK_PATH


def register_webhooks() -> dict:
	"""(Re)subscribe to every topic at the current Public Site URL; drop our old subscriptions."""
	from retainflow.services import shopify_client

	settings = frappe.get_single("Shopify Settings")
	url = callback_url(settings.public_site_url)

	for hook in shopify_client.list_webhooks():
		if (hook.get("uri") or "").endswith(CALLBACK_PATH):
			shopify_client.delete_webhook(hook["id"])

	created, errors = [], []
	for topic in TOPICS:
		try:
			shopify_client.create_webhook(topic, url)
			created.append(topic)
		except Exception as e:
			errors.append(f"{topic}: {e!s}")

	status = f"{len(created)}/{len(TOPICS)} subscribed to {url}"
	if errors:
		status += "\n" + "\n".join(errors)
	settings.db_set({"webhooks_registered_at": now_datetime(), "webhook_status": status})
	return {"created": created, "errors": errors, "message": status}
