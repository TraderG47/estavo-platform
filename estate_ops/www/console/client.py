"""One client, read-only: its licence fields, its prepaid subscription credit with the latest entries, and its statements, invoices and
receipts (each a download). Operator role only."""
import frappe

from estate_ops import console_views

no_cache = 1


def get_context(context):
	context.no_cache = 1
	if not frappe.conf.get("estavo_console"):
		frappe.throw("Not found", frappe.DoesNotExistError)
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = "/login?redirect-to=/console"
		raise frappe.Redirect
	console_views.require_operator()
	context.c = console_views.client(frappe.form_dict.get("id") or "")
	context.error = context.c.get("error")
	context.money = console_views.money
	return context
