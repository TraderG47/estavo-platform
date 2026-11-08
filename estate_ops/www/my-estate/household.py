import frappe

from estate_ops.portal import actions, pages

no_cache = 1


def get_context(context):
	pages.resident_context(context)
	if pages.is_post():
		try:
			if frappe.form_dict.get("action") == "remove_deputy":
				name = actions.remove_deputy(context.contact, context.customer)
				pages.flash(f"{name} is no longer your deputy.")
			else:
				name = actions.appoint_deputy(context.contact, context.customer, frappe.form_dict.get("row"))
				pages.flash(f"{name} is now your deputy.")
		except (frappe.ValidationError, frappe.PermissionError) as e:
			pages.flash(frappe.utils.strip_html(str(e)), "err")
		pages.redirect("/my-estate/household")
	context.members = pages.household_data(context.unit)
	context.has_deputy = any(m.role == "Deputy" for m in context.members)
	return context
