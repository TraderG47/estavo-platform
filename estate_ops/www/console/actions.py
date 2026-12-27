"""The operators' action screen (console v2): every action asks for what it needs, shows what it will do, and runs only after you confirm."""
import frappe

from estate_ops.console_actions import FORMS
from estate_ops.sso import OPERATOR_ROLE

no_cache = 1


def get_context(context):
	context.no_cache = 1
	if not frappe.conf.get("estavo_console"):
		frappe.throw("Not found", frappe.DoesNotExistError)
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = "/login?redirect-to=/console/actions"
		raise frappe.Redirect
	if OPERATOR_ROLE not in frappe.get_roles():
		frappe.throw("Operators only", frappe.PermissionError)
	context.forms = FORMS
	context.csrf_token = frappe.sessions.get_csrf_token()
	context.full_name = frappe.db.get_value("User", frappe.session.user, "full_name")
	return context
