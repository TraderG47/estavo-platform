import frappe

from estate_ops.portal import documents, pages

no_cache = 1


def get_context(context):
	pages.resident_context(context)
	context.rows = frappe.get_all(
		"Payment Entry", filters={"party_type": "Customer", "party": context.customer, "docstatus": 1},
		fields=["name", "posting_date", "paid_amount", "unallocated_amount", "reference_no", "gateway_our_reference", "gateway_reference"],
		order_by="posting_date desc", limit=100,
	)
	for row in context.rows:
		row["refs"] = documents.payment_references(row)
	context.attempts = frappe.get_all(  # failed and expired attempts stay on the record
		"Gateway Transaction", filters={"customer": context.customer, "status": ["in", ["EXPIRED", "FAILED", "MISMATCH", "NEEDS_REVIEW"]]},
		fields=["our_ref", "creation", "gross_amount", "status"], order_by="creation desc", limit=50,
	)
	return context
