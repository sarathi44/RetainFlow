"""
Shopify Admin GraphQL client.

All new Shopify calls (and every write back to the store) go through
`graphql()`. Authentication reuses the client-credentials token from
`retainflow.shopify_api`, so there is a single token cache.
"""

import time

import frappe
import requests

from retainflow.shopify_api import (
	DEFAULT_API_VERSION,
	clean_shopify_url,
	get_access_token,
	get_configured_credentials,
)

MAX_THROTTLE_RETRIES = 3


class ShopifyUserError(frappe.ValidationError):
	"""A mutation was rejected by Shopify (its `userErrors` were not empty)."""


def customer_gid(customer_id: str | int) -> str:
	return f"gid://shopify/Customer/{customer_id}"


def _is_throttled(errors: list) -> bool:
	return any((e.get("extensions") or {}).get("code") == "THROTTLED" for e in errors)


def graphql(query: str, variables: dict | None = None) -> dict:
	"""Run a query or mutation against the Admin API and return its `data`."""
	shop_url, client_id, client_secret = get_configured_credentials()
	token = get_access_token(shop_url, client_id, client_secret)
	endpoint = f"https://{clean_shopify_url(shop_url)}/admin/api/{DEFAULT_API_VERSION}/graphql.json"
	headers = {"Content-Type": "application/json", "X-Shopify-Access-Token": token}
	payload = {"query": query, "variables": variables or {}}

	for attempt in range(MAX_THROTTLE_RETRIES + 1):
		try:
			response = requests.post(endpoint, json=payload, headers=headers, timeout=30)
		except requests.RequestException as e:
			frappe.throw(f"Network error while calling Shopify: {e!s}")

		if response.status_code == 429 and attempt < MAX_THROTTLE_RETRIES:
			time.sleep(float(response.headers.get("Retry-After") or 2))
			continue
		if response.status_code != 200:
			frappe.throw(f"Shopify GraphQL API returned error {response.status_code}: {response.text}")

		body = response.json()
		errors = body.get("errors") or []
		if errors and _is_throttled(errors) and attempt < MAX_THROTTLE_RETRIES:
			time.sleep(2 * (attempt + 1))
			continue
		if errors:
			frappe.throw(f"Shopify returned errors: {errors}")
		return body["data"]

	frappe.throw("Shopify kept throttling the request; try again later.")


def mutate(query: str, variables: dict, field: str) -> dict:
	"""Run a mutation and raise if Shopify reports `userErrors` for it."""
	result = graphql(query, variables)[field]
	user_errors = result.get("userErrors") or []
	if user_errors:
		messages = "; ".join(f"{'.'.join(e.get('field') or [])}: {e.get('message')}" for e in user_errors)
		raise ShopifyUserError(f"Shopify rejected {field}: {messages}")
	return result


def get_shop() -> dict:
	return graphql("{ shop { name email myshopifyDomain currencyCode ianaTimezone } }")["shop"]


# --- Customer writes ---

TAGS_ADD = """
mutation tagsAdd($id: ID!, $tags: [String!]!) {
	tagsAdd(id: $id, tags: $tags) { userErrors { field message } }
}
"""

TAGS_REMOVE = """
mutation tagsRemove($id: ID!, $tags: [String!]!) {
	tagsRemove(id: $id, tags: $tags) { userErrors { field message } }
}
"""

METAFIELDS_SET = """
mutation metafieldsSet($metafields: [MetafieldsSetInput!]!) {
	metafieldsSet(metafields: $metafields) { userErrors { field message } }
}
"""

METAFIELDS_DELETE = """
mutation metafieldsDelete($metafields: [MetafieldIdentifierInput!]!) {
	metafieldsDelete(metafields: $metafields) { userErrors { field message } }
}
"""


def add_tags(owner_gid: str, tags: list[str]):
	if tags:
		mutate(TAGS_ADD, {"id": owner_gid, "tags": tags}, "tagsAdd")


def remove_tags(owner_gid: str, tags: list[str]):
	if tags:
		mutate(TAGS_REMOVE, {"id": owner_gid, "tags": tags}, "tagsRemove")


def set_metafields(owner_gid: str, namespace: str, values: dict[str, tuple[str, str]]):
	"""values: {key: (type, value)}, e.g. {"points": ("number_integer", "120")}."""
	if not values:
		return
	metafields = [
		{"ownerId": owner_gid, "namespace": namespace, "key": key, "type": type_, "value": value}
		for key, (type_, value) in values.items()
	]
	mutate(METAFIELDS_SET, {"metafields": metafields}, "metafieldsSet")


def delete_metafields(owner_gid: str, namespace: str, keys: list[str]):
	if keys:
		metafields = [{"ownerId": owner_gid, "namespace": namespace, "key": key} for key in keys]
		mutate(METAFIELDS_DELETE, {"metafields": metafields}, "metafieldsDelete")


# --- Discount codes (rewards) ---

DISCOUNT_CODE_BASIC_CREATE = """
mutation discountCodeBasicCreate($basicCodeDiscount: DiscountCodeBasicInput!) {
	discountCodeBasicCreate(basicCodeDiscount: $basicCodeDiscount) {
		codeDiscountNode { id }
		userErrors { field message }
	}
}
"""

DISCOUNT_CODE_FREE_SHIPPING_CREATE = """
mutation discountCodeFreeShippingCreate($freeShippingCodeDiscount: DiscountCodeFreeShippingInput!) {
	discountCodeFreeShippingCreate(freeShippingCodeDiscount: $freeShippingCodeDiscount) {
		codeDiscountNode { id }
		userErrors { field message }
	}
}
"""

DISCOUNT_CODE_DEACTIVATE = """
mutation discountCodeDeactivate($id: ID!) {
	discountCodeDeactivate(id: $id) {
		codeDiscountNode { id }
		userErrors { field message }
	}
}
"""


def create_customer_discount(
	customer_id: str,
	code: str,
	title: str,
	reward_type: str,
	value: float,
	minimum_order: float,
	starts_at: str,
	ends_at: str | None,
) -> str:
	"""
	Create a single-use discount code that only this customer can use and
	return its id. reward_type: Fixed amount off / Percentage off / Free shipping.
	"""
	common = {
		"title": title,
		"code": code,
		"startsAt": starts_at,
		"endsAt": ends_at,
		"usageLimit": 1,
		"appliesOncePerCustomer": True,
		"context": {"customers": {"add": [customer_gid(customer_id)]}},
	}
	if minimum_order and minimum_order > 0:
		common["minimumRequirement"] = {"subtotal": {"greaterThanOrEqualToSubtotal": f"{minimum_order:.2f}"}}

	if reward_type == "Free shipping":
		discount = {
			**common,
			"destination": {"all": True},
			"combinesWith": {"orderDiscounts": True, "productDiscounts": True},
		}
		result = mutate(
			DISCOUNT_CODE_FREE_SHIPPING_CREATE,
			{"freeShippingCodeDiscount": discount},
			"discountCodeFreeShippingCreate",
		)
	else:
		if reward_type == "Percentage off":
			discount_value = {"percentage": round(value / 100.0, 4)}
		else:
			discount_value = {"discountAmount": {"amount": f"{value:.2f}", "appliesOnEachItem": False}}
		discount = {
			**common,
			"customerGets": {"value": discount_value, "items": {"all": True}},
			"combinesWith": {"orderDiscounts": False, "productDiscounts": True, "shippingDiscounts": True},
		}
		result = mutate(
			DISCOUNT_CODE_BASIC_CREATE, {"basicCodeDiscount": discount}, "discountCodeBasicCreate"
		)
	return result["codeDiscountNode"]["id"]


def deactivate_discount(discount_id: str):
	mutate(DISCOUNT_CODE_DEACTIVATE, {"id": discount_id}, "discountCodeDeactivate")


# --- Webhooks ---

WEBHOOK_CREATE = """
mutation webhookSubscriptionCreate($topic: WebhookSubscriptionTopic!, $sub: WebhookSubscriptionInput!) {
	webhookSubscriptionCreate(topic: $topic, webhookSubscription: $sub) {
		webhookSubscription { id }
		userErrors { field message }
	}
}
"""

WEBHOOK_DELETE = """
mutation webhookSubscriptionDelete($id: ID!) {
	webhookSubscriptionDelete(id: $id) {
		deletedWebhookSubscriptionId
		userErrors { field message }
	}
}
"""

WEBHOOK_LIST = """
{
	webhookSubscriptions(first: 100) {
		edges { node { id topic uri } }
	}
}
"""


def list_webhooks() -> list[dict]:
	edges = graphql(WEBHOOK_LIST)["webhookSubscriptions"]["edges"]
	return [
		{
			"id": e["node"]["id"],
			"topic": e["node"]["topic"],
			"uri": e["node"].get("uri"),
		}
		for e in edges
	]


def create_webhook(topic: str, uri: str) -> str:
	result = mutate(
		WEBHOOK_CREATE,
		{"topic": topic, "sub": {"uri": uri, "format": "JSON"}},
		"webhookSubscriptionCreate",
	)
	return result["webhookSubscription"]["id"]


def delete_webhook(webhook_id: str):
	mutate(WEBHOOK_DELETE, {"id": webhook_id}, "webhookSubscriptionDelete")
