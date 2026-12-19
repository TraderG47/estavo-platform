import frappe

from estate_ops.portal import pages

no_cache = 1


def get_context(context):
	pages.resident_context(context)
	user = frappe.session.user
	full_name, mobile, email = frappe.db.get_value("Contact", context.contact, ["full_name", "mobile_no", "email_id"])
	user_email = frappe.db.get_value("User", user, "email") or user
	context.full_name, context.whatsapp = full_name, mobile
	context.email = email or user_email
	context.login = user
	context.placeholder = bool(frappe.db.get_value("User", user, "is_placeholder_email")) or user_email.endswith(("@residents.example", "@residents.invalid"))
	return context
