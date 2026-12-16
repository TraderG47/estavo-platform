import frappe

from estate_ops.announcements import board

no_cache = 1


def get_context(context):
	if frappe.session.user == "Guest":
		frappe.redirect("/login?redirect-to=/my-estate/notices")
	context.no_cache = 1
	context.show_sidebar = 0
	context.csrf_token = frappe.local.session.data.get("csrf_token") if frappe.local.session.data else ""
	wanted = frappe.form_dict.get("notice")
	found = board.own_recipient(wanted) if wanted else None
	if found:
		context.notice = board.view(*found)
		frappe.db.commit()
	else:
		context.notices = board.listing()
	return context
