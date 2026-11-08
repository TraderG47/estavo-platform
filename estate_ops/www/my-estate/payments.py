import frappe

from estate_ops.portal import pages

no_cache = 1


def get_context(context):
	pages.resident_context(context)
	context.rows = frappe.get_all(
		"Payment Entry", filters={"party_type": "Customer", "party": context.customer, "docstatus": 1},
		fields=["name", "posting_date", "paid_amount", "unallocated_amount"], order_by="posting_date desc", limit=100,
	)
	return context
