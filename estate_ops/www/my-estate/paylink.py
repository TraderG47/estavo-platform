import frappe

from estate_ops.payments import portal as payments_portal
from estate_ops.portal import link_log, pages, paylink

no_cache = 1


def get_context(context):
	context.no_cache = 1
	context.show_sidebar = 0
	customer, state = paylink.read_token(frappe.form_dict.get("token"))
	context.state = state
	if state != "ok":
		link_log.pay_link(frappe.form_dict.get("token"))
		frappe.local.response["http_status_code"] = 410 if state == "expired" else 404
		return context
	context.customer = customer
	context.customer_name = frappe.db.get_value("Customer", customer, "customer_name")
	context.update(pages.pay_screen(customer))
	context.gateway = payments_portal.page_state(customer, frappe.form_dict.get("token"))
	context.expires = paylink.expiry_of(frappe.form_dict.get("token"))
	return context
