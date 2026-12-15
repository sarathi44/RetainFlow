import frappe

from retainflow.loyalty import award_birthday_bonuses, run_tier_review, send_nudges
from retainflow.rewards import expire_rewards
from retainflow.shopify_api import sync_customers, sync_orders, sync_products


def run_scheduled_sync(settings):
	"""Customers first, so new orders can be linked to them and earn loyalty points."""
	try:
		sync_customers(limit=50)
	except Exception:
		# already written to the Error Log and Sync Log; orders still sync
		frappe.db.rollback()
	sync_orders(limit=settings.order_sync_limit or 50)


def run_safely(job, *args):
	"""Run one daily job; a failure is logged and does not stop the others."""
	try:
		job(*args)
		frappe.db.commit()
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title=f"RetainFlow daily job {job.__name__} failed", message=frappe.get_traceback())


def hourly():
	"""Scheduled task run hourly."""
	settings = frappe.get_single("Shopify Settings")
	if settings.enable_sync and settings.sync_frequency == "Hourly":
		run_scheduled_sync(settings)


def daily():
	"""Scheduled task run daily."""
	settings = frappe.get_single("Shopify Settings")
	if settings.enable_sync:
		if settings.sync_frequency == "Daily":
			run_safely(run_scheduled_sync, settings)
		run_safely(sync_products)

	run_safely(run_tier_review)
	run_safely(expire_rewards)
	run_safely(award_birthday_bonuses)
	run_safely(send_nudges)
