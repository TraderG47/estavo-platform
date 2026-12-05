import frappe

from estate_ops.access import gates
from estate_ops.access.gate import GATE_ROLES
from estate_ops.utils import lifecycle

no_cache = 1


def get_context(context):
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = "/login?redirect-to=/gate"
		raise frappe.Redirect
	if not GATE_ROLES & set(frappe.get_roles()):
		frappe.throw("The gate page is for the Security Gate role.", frappe.PermissionError)
	context.no_cache = 1
	context.guard = frappe.db.get_value("User", frappe.session.user, "full_name")
	company = gates.guard_company(frappe.session.user)
	companies = [company] if company else frappe.get_all("Estate Settings", pluck="name")
	context.show_exits = any(lifecycle.is_enabled(c, "enable_gate_exit_check") for c in companies)
	return context
