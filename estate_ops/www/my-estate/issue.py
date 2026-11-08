import frappe

from estate_ops.portal import issues, pages

no_cache = 1


def get_context(context):
	# Route: /my-estate/issues/<issue> (hooks.website_route_rules).
	pages.resident_context(context)
	name = frappe.form_dict.get("issue")
	issue = issues.own_issue(name, context.customer)
	if pages.is_post():
		action = frappe.form_dict.get("action")
		by = frappe.db.get_value("Contact", context.contact, "full_name")
		try:
			if action == "confirm":
				issues.confirm(name, context.customer, by)
				pages.flash("Thank you. This issue is now closed.")
			elif action == "reopen":
				issues.reopen(name, context.contact, context.customer, frappe.form_dict.get("comment"), by)
				pages.flash("Issue reopened.")
			else:
				issues.add_comment(name, context.contact, context.customer, frappe.form_dict.get("comment"), frappe.request.files.getlist("photos"))
				pages.flash("Comment added.")
		except (frappe.ValidationError, frappe.PermissionError) as e:
			pages.flash(frappe.utils.strip_html(str(e)), "err")
		pages.redirect(f"/my-estate/issues/{name}")
	context.issue = issue
	context.status_label = issues.label(issue.status)
	context.thread = issues.thread(issue)
	context.can_reopen = issues.can_reopen(issue)
	context.closed = issue.status == "Closed"
	return context
