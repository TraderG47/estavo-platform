import frappe

from estate_ops.portal import pages

no_cache = 1


def get_context(context):
	pages.resident_context(context)
	context.rows = frappe.get_all(
		"Issue", filters={"customer": context.customer}, fields=["name", "subject", "status", "opening_date"],
		order_by="opening_date desc", limit=100,
	)
	return context
