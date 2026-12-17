"""
Loyalty emails to shoppers.

Sent through Frappe's outgoing email queue (the default outgoing Email
Account), only when Loyalty Settings > Send Customer Emails and the event's own
switch are on. The wording lives in Email Templates named "RetainFlow - ...",
created from TEMPLATES below and editable by the merchant (Jinja, with
`customer`, `shop` and the event's values in context).

Imports, back-fills and recalculations run inside
`loyalty.muted_notifications()`, so they never email anyone.
"""

import frappe
from frappe.utils import cint, fmt_money

TEMPLATES = {
	"points_earned": {
		"setting": "email_points_earned",
		"name": "RetainFlow - Points Earned",
		"subject": "You earned {{ points }} points at {{ shop.name }}",
		"body": """<p>Hi {{ customer.first_name }},</p>
<p>Thanks for order {{ order }}! You earned <b>{{ points }} points</b>.</p>
<p>Your balance is now <b>{{ customer.loyalty_points }} points</b>{% if customer.loyalty_tier %}
and you are a <b>{{ customer.loyalty_tier }}</b> member{% endif %}.</p>
<p><a href="{{ shop.url }}">Visit {{ shop.name }}</a> to see your rewards.</p>""",
	},
	"tier_upgrade": {
		"setting": "email_tier_upgrade",
		"name": "RetainFlow - Tier Upgrade",
		"subject": "Welcome to {{ new_tier }}, {{ customer.first_name }}!",
		"body": """<p>Hi {{ customer.first_name }},</p>
<p>Great news: you moved up from {{ old_tier }} to <b>{{ new_tier }}</b>.</p>
{% if perks %}<p>Your {{ new_tier }} perks:</p><ul>{% for p in perks %}<li>{{ p }}</li>{% endfor %}</ul>{% endif %}
<p><a href="{{ shop.url }}">Shop at {{ shop.name }}</a></p>""",
	},
	"reward_issued": {
		"setting": "email_reward_issued",
		"name": "RetainFlow - Reward Issued",
		"subject": "Your {{ reward }} code from {{ shop.name }}",
		"body": """<p>Hi {{ customer.first_name }},</p>
<p>Here is your reward: <b>{{ description }}</b>.</p>
<p style="font-size:20px;letter-spacing:2px"><b>{{ code }}</b></p>
<p>Enter it at checkout. It works once, only for you{% if expires_on %}, until {{ frappe.utils.formatdate(expires_on) }}{% endif %}.</p>
<p>Points left: {{ customer.loyalty_points }}.</p>""",
	},
	"birthday_bonus": {
		"setting": "email_birthday_bonus",
		"name": "RetainFlow - Birthday Bonus",
		"subject": "Happy birthday from {{ shop.name }}! 🎂",
		"body": """<p>Happy birthday, {{ customer.first_name }}!</p>
<p>We added <b>{{ points }} bonus points</b> to your account. Your balance is now
<b>{{ customer.loyalty_points }} points</b>.</p>
<p><a href="{{ shop.url }}">Treat yourself at {{ shop.name }}</a></p>""",
	},
	"downgrade_warning": {
		"setting": "email_downgrade_warning",
		"name": "RetainFlow - Tier Downgrade Warning",
		"subject": "Keep your {{ customer.loyalty_tier }} status at {{ shop.name }}",
		"body": """<p>Hi {{ customer.first_name }},</p>
<p>You haven't quite reached the {{ customer.loyalty_tier }} level this year, so on
{{ frappe.utils.formatdate(due) }} you will move to <b>{{ new_tier }}</b>.</p>
<p>Shop before then to keep your {{ customer.loyalty_tier }} perks.</p>
<p><a href="{{ shop.url }}">Visit {{ shop.name }}</a></p>""",
	},
	"nudge": {
		"setting": "email_nudge",
		"name": "RetainFlow - Almost Next Tier",
		"subject": "You're close to {{ new_tier }} at {{ shop.name }}",
		"body": """<p>Hi {{ customer.first_name }},</p>
<p>You are only <b>{{ gap_text }}</b> away from <b>{{ new_tier }}</b>.</p>
<p><a href="{{ shop.url }}">Shop at {{ shop.name }}</a></p>""",
	},
}


def ensure_templates():
	"""Create any missing 'RetainFlow - ...' Email Template (merchant edits are kept)."""
	for spec in TEMPLATES.values():
		if not frappe.db.exists("Email Template", spec["name"]):
			frappe.get_doc(
				{
					"doctype": "Email Template",
					"name": spec["name"],
					"subject": spec["subject"],
					"use_html": 1,
					"response_html": spec["body"],
				}
			).insert(ignore_permissions=True)


def shop_context() -> dict:
	settings = frappe.db.get_singles_dict("Shopify Settings")
	domain = settings.get("myshopify_domain") or settings.get("shopify_url") or ""
	return {
		"name": settings.get("shop_name") or "our store",
		"url": f"https://{domain}" if domain else "",
		"currency": settings.get("currency") or "",
	}


def is_enabled(event: str) -> bool:
	if frappe.flags.retainflow_mute_notifications:
		return False
	settings = frappe.get_cached_doc("Loyalty Settings")
	return bool(
		cint(settings.get("send_customer_emails")) and cint(settings.get(TEMPLATES[event]["setting"]))
	)


def render(event: str, customer: str, **values) -> tuple[str, str, str] | None:
	"""(recipient, subject, message) for an event, or None when there is no email address."""
	from retainflow.api import describe_perks
	from retainflow.loyalty import get_tier_perk

	doc = frappe.db.get_value(
		"Shopify Customer",
		customer,
		["name", "customer_name", "email", "loyalty_points", "loyalty_tier", "currency"],
		as_dict=True,
	)
	if not doc or not doc.email:
		return None
	doc.first_name = (doc.customer_name or "").split(" ")[0] or "there"
	shop = shop_context()

	context = {"customer": doc, "shop": shop, **values}
	if event == "tier_upgrade":
		perk = get_tier_perk(values.get("new_tier"))
		context["perks"] = [
			f"{p['label']}: {p['value']}"
			for p in describe_perks(perk, shop["currency"])
			if p["label"] != "Shopify tag" and p["value"] not in ("None", "Standard", "1×")  # noqa: RUF001
		]
	if event == "nudge":
		gap = values.get("gap") or 0
		context["gap_text"] = (
			f"{cint(gap)} points"
			if values.get("basis") == "points"
			else fmt_money(gap, currency=shop["currency"] or doc.currency)
		)

	spec = TEMPLATES[event]
	template = frappe.db.get_value(
		"Email Template", spec["name"], ["subject", "use_html", "response_html", "response"], as_dict=True
	)
	subject = template.subject if template else spec["subject"]
	body = (template.response_html if template.use_html else template.response) if template else spec["body"]
	return doc.email, frappe.render_template(subject, context), frappe.render_template(body or "", context)


def notify(event: str, customer: str, **values) -> bool:
	"""Queue the event's email to the customer. Returns True when one was queued."""
	if not is_enabled(event):
		return False
	try:
		rendered = render(event, customer, **values)
		if not rendered:
			return False
		recipient, subject, message = rendered
		frappe.sendmail(
			recipients=[recipient],
			subject=subject,
			message=message,
			reference_doctype="Shopify Customer",
			reference_name=customer,
		)
		return True
	except Exception:
		# an email problem must never break order sync or a redemption
		frappe.log_error(
			title=f"RetainFlow email '{event}' failed for {customer}", message=frappe.get_traceback()
		)
		return False
