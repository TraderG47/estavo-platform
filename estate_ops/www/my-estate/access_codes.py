import frappe

from estate_ops.access import qr, service
from estate_ops.portal import actions, pages

no_cache = 1


def get_context(context):
	pages.resident_context(context)
	form = frappe.form_dict
	if pages.is_post():
		try:
			if form.get("action") == "cancel":
				actions.cancel_code(context.contact, context.customer, form.get("code"))
				pages.flash("Code cancelled. The gate will no longer accept it.")
			else:
				code, error = actions.create_code(context.contact, context.customer, form)
				if error:
					pages.flash(error, "err")
				else:
					pages.flash("Code created.")
					pages.redirect(f"/my-estate/access-codes?new={code.name}")
		except (frappe.ValidationError, frappe.PermissionError) as e:
			pages.flash(frappe.utils.strip_html(str(e)), "err")
		pages.redirect("/my-estate/access-codes")

	context.update(pages.codes_data(context.unit, context.contact, context.customer, form.get("type") or None, form.get("status") or None))
	context.forms = pages.code_forms(context.contact, context.customer)
	context.filter_type, context.filter_status = form.get("type") or "", form.get("status") or ""
	context.new_code = None
	if form.get("new"):
		doc = frappe.db.get_value("Access Code", form.get("new"), ["name", "code", "visitor", "code_type", "valid_to", "max_uses", "unit", "status"], as_dict=True)
		if doc and doc.unit == context.unit and doc.status == "Active":
			doc.share_url = pages.share_link(doc)
			doc.time_left = service.time_left_text(doc.valid_to)
			context.new_code = doc
	context.show_cancel = True
	context.qr_on = bool(context.unit) and qr.enabled(frappe.db.get_value("Unit", context.unit, "company"))
	if context.qr_on:
		for row in context.active_codes:
			row["qr"] = qr.portal_card(row["name"])
		if context.new_code:
			context.new_code.qr = qr.portal_card(context.new_code.name)
	return context
