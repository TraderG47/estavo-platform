import frappe

from estate_ops.portal import issuelink, issues, link_log

no_cache = 1


def get_context(context):
	# Route: /i/<token> (hooks.website_route_rules). No session: the token opens this one issue.
	context.no_cache = 1
	context.show_sidebar = 0
	token = frappe.form_dict.get("token")
	name, state = issuelink.read_token(token)
	context.state, context.token = state, token
	if state != "ok":
		link_log.issue_link(frappe.form_dict.get("token"))
		frappe.local.response["http_status_code"] = 410 if state == "expired" else 404
		return context
	issue = issues.own_issue(name, frappe.db.get_value("Issue", name, "customer"))
	context.issue = issue
	context.status_label = issues.label(issue.status)
	context.thread = issues.thread(issue, file_url=lambda f: f"/api/method/estate_ops.portal.issuelink.file?token={token}&file={f}")
	context.can_reopen = issues.can_reopen(issue)
	context.closed = issue.status == "Closed"
	context.flash_text = frappe.cache.get_value(f"issuelink_flash:{name}")
	if context.flash_text:
		frappe.cache.delete_value(f"issuelink_flash:{name}")
	return context
