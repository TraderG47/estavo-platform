"""The operators' landing page on the console site (until console v1): the tenants and an Open link for each. Operator role
only; it shows no data of any tenant and grants no permission (the Open link is the ordinary single sign-on)."""
import frappe

from estate_ops.sso import OPERATOR_ROLE

no_cache = 1


def tenants() -> list:
	"""One row per registered tenant client: its site name and the admin-channel address that starts the sign-in."""
	rows = []
	for c in frappe.get_all("OAuth Client", fields=["name", "app_name", "default_redirect_uri"], order_by="name"):
		uri = c.default_redirect_uri or ""
		base = uri.split("/api/", 1)[0]
		rows.append({"site": c.name, "open": f"{base}/api/method/estate_ops.sso.login" if base.startswith("https://") else ""})
	return rows


def get_context(context):
	context.no_cache = 1
	if not frappe.conf.get("estavo_console"):
		frappe.throw("Not found", frappe.DoesNotExistError)
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = "/login?redirect-to=/console"
		raise frappe.Redirect
	if OPERATOR_ROLE not in frappe.get_roles():
		frappe.throw("Operators only", frappe.PermissionError)
	context.tenants = tenants()
	context.full_name = frappe.db.get_value("User", frappe.session.user, "full_name")
	return context
