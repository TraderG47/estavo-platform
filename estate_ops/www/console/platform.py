"""Flexsource's own platform settings (VAT and the tax number, with their history), the platform's books for the month and every open
alert, read-only. The rate table and the health panel are not built yet and say so. Operator role only."""
import frappe

from estate_ops import console_views

no_cache = 1


def get_context(context):
	context.no_cache = 1
	if not frappe.conf.get("estavo_console"):
		frappe.throw("Not found", frappe.DoesNotExistError)
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = "/login?redirect-to=/console/platform"
		raise frappe.Redirect
	console_views.require_operator()
	context.p = console_views.platform()
	context.error = context.p.get("error")
	context.money = console_views.money
	return context
