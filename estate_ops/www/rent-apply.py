import frappe

from estate_ops.rentals import apply_page

no_cache = 1


def get_context(context):
	# Route: /rent-apply/<token> (hooks.website_route_rules). No session: the token opens this one registration.
	context.no_cache = 1
	context.show_sidebar = 0
	token = frappe.form_dict.get("token")
	context.token = token
	context.page = apply_page.state(token)
	context.flash_text = apply_page.take_flash(token)
	if not context.page["ok"]:
		frappe.local.response["http_status_code"] = 404
	return context
