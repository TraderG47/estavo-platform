import frappe

from estate_ops.licensing import credit

no_cache = 1


def get_context(context):
	context.no_cache = 1
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = "/login?redirect-to=/subscription-credit"
		raise frappe.Redirect
	credit.require_staff()
	context.title = "Prepaid subscription credit"
	context.credit = credit.view()
	context.csrf_token = frappe.sessions.get_csrf_token()
	return context
