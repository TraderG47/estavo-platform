import frappe

from estate_ops.access.gate import GATE_ROLES

no_cache = 1


def get_context(context):
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = "/login?redirect-to=/gate"
		raise frappe.Redirect
	if not GATE_ROLES & set(frappe.get_roles()):
		frappe.throw("The gate page is for the Security Gate role.", frappe.PermissionError)
	context.no_cache = 1
	context.guard = frappe.db.get_value("User", frappe.session.user, "full_name")
	return context
