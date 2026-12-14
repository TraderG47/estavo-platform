import frappe

from estate_ops.portal import link_log, shortlink

no_cache = 1


def get_context(context):
	# Route: /l/<token> (hooks.website_route_rules).
	context.no_cache = 1
	context.show_sidebar = 0
	link = shortlink.target(frappe.form_dict.get("token"))
	if link:
		frappe.local.flags.redirect_location = link
		raise frappe.Redirect(302)  # never a permanent redirect: browsers would remember it
	link_log.record("Invalid or expired login link")
	frappe.local.response["http_status_code"] = 410
	return context
