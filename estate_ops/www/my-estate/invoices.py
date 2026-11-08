import frappe

from estate_ops.portal import pages

no_cache = 1


def get_context(context):
	pages.resident_context(context)
	context.rows = frappe.get_all(
		"Sales Invoice", filters={"customer": context.customer, "docstatus": 1},
		fields=["name", "posting_date", "due_date", "grand_total", "outstanding_amount", "charge_kind"],
		order_by="posting_date desc", limit=100,
	)
	return context
