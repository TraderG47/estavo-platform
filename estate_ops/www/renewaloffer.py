import frappe

from estate_ops.rentals import offer_page

no_cache = 1


def get_context(context):
	# Route: /renewal-offer/<token> (hooks.website_route_rules). No session: the token opens this one offer and nothing else.
	context.no_cache = 1
	context.show_sidebar = 0
	token = frappe.form_dict.get("token")
	context.token = token
	context.page = offer_page.state(token)
	context.flash_text = offer_page.take_flash(token)
	return context
