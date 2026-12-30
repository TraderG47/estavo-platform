import frappe

from estate_ops.rentals import statements

no_cache = 1


def get_context(context):
	if frappe.session.user == "Guest":
		frappe.redirect("/login?redirect-to=/my-estate/tenancy")
	context.no_cache = 1
	context.show_sidebar = 0
	context.tenancies = statements.tenancies_of()
	return context
