import frappe

from estate_ops.portal import accounts, landlord, moveout, ownership, pages

no_cache = 1


def get_context(context):
	accounts.require_login()
	context.no_cache = 1
	units = landlord.units_for_user()
	if not units:
		frappe.throw("This page is for property owners.", frappe.PermissionError)
	if pages.is_post():
		form = frappe.form_dict
		try:
			if form.get("action") == "clear_exit":
				if not form.get("cleared"):
					frappe.throw("Tick \"Cleared for exit\" first.")
				moveout.landlord_clear(form.get("request"))
				pages.flash("Thank you. The exit is cleared.")
			elif form.get("action") == "change_owner":
				ownership.submit(form.get("unit"), form.get("effective_date"), ownership.owners_from_form(form))
				pages.flash("Your change of ownership was sent to the estate office.")
		except (frappe.ValidationError, frappe.PermissionError) as e:
			frappe.db.rollback()
			pages.flash(frappe.utils.strip_html(str(e)), "err")
		pages.redirect("/my-estate/properties")
	context.flash = pages.pop_flash()
	context.csrf_token = frappe.local.session.data.get("csrf_token") if frappe.local.session.data else None
	context.properties = landlord.properties()
	return context
