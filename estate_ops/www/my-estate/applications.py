import frappe

from estate_ops.rentals import apply_page

no_cache = 1


def get_context(context):
	if frappe.session.user == "Guest":
		frappe.redirect("/login?redirect-to=/my-estate/applications")
	context.no_cache = 1
	context.show_sidebar = 0
	context.csrf_token = frappe.local.session.data.get("csrf_token") if frappe.local.session.data else ""
	context.waiting = apply_page.waiting_for()
	from estate_ops.rentals import exits

	context.exit_requests = exits.waiting_for_owner()
	key = f"rent_owner_flash:{frappe.session.user}"
	context.flash_text = frappe.cache.get_value(key)
	if context.flash_text:
		frappe.cache.delete_value(key)
	return context
