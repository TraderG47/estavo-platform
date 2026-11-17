import frappe

from estate_ops.portal import issues, pages

no_cache = 1


def get_context(context):
	pages.resident_context(context)
	if pages.is_post():
		try:
			issue = issues.raise_issue(
				context.contact, context.customer, frappe.form_dict.get("category"), frappe.form_dict.get("subject"),
				frappe.form_dict.get("description"), frappe.request.files.getlist("photos"),
			)
			pages.flash(f"Your report {issue.name} has been logged.")
			pages.redirect(f"/my-estate/issues/{issue.name}")
		except (frappe.ValidationError, frappe.PermissionError) as e:
			pages.flash(frappe.utils.strip_html(str(e)), "err")
			pages.redirect("/my-estate/issues")
	context.rows = issues.list_for(context.customer)
	context.categories = issues.offered_categories(context.customer)
	return context
