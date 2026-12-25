"""The operators' home on the console site (console v1): every client with its licence, credit and alerts, and an Open link for each.
Operator role only; read-only (the figures come from estavo-hooks), and no permission is widened."""
import frappe

from estate_ops import console_views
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


def merge(rows: list, summaries: list) -> list:
	"""Each Open row with what estavo-hooks knows of that client (matched by site name); a client hooks does not know still shows."""
	by_site = {s["site"]: s for s in summaries}
	return [{**r, "info": by_site.get(r["site"])} for r in rows]


def get_context(context):
	context.no_cache = 1
	if not frappe.conf.get("estavo_console"):
		frappe.throw("Not found", frappe.DoesNotExistError)
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = "/login?redirect-to=/console"
		raise frappe.Redirect
	if OPERATOR_ROLE not in frappe.get_roles():
		frappe.throw("Operators only", frappe.PermissionError)
	data = console_views.clients()
	context.error = data.get("error")
	context.tenants = merge(tenants(), data.get("clients") or [])
	context.money = console_views.money
	context.full_name = frappe.db.get_value("User", frappe.session.user, "full_name")
	return context
