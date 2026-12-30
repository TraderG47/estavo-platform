import frappe

from estate_ops.rentals import exits

no_cache = 1


def get_context(context):
	# Route: /exit-check/<code> (hooks.website_route_rules). No session: the code in the certificate's link confirms that one certificate is genuine, and shows no amounts.
	context.no_cache = 1
	context.show_sidebar = 0
	context.page = exits.verify(frappe.form_dict.get("code"))
	return context
