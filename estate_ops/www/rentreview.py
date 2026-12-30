import frappe

from estate_ops.rentals import review_page

no_cache = 1


def get_context(context):
	# Route: /rent-review/<token> (hooks.website_route_rules). No session: the token opens this one notice and nothing else.
	context.no_cache = 1
	context.show_sidebar = 0
	token = frappe.form_dict.get("token")
	context.token = token
	review_page.opened(token)
	context.page = review_page.state(token)
	context.flash_text = review_page.take_flash(token)
	return context
