import frappe

from estate_ops.portal import documents

no_cache = 1


def get_context(context):
	# Route: /my-estate/receipt/<payment> (hooks.website_route_rules).
	context.no_cache = 1
	context.receipt = documents.authorised_receipt(frappe.form_dict.get("payment"))
	return context
