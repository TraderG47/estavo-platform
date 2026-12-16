import frappe

from estate_ops.announcements import board

no_cache = 1


def get_context(context):
	# Route: /n/<token> (hooks.website_route_rules). No session: the token opens this one notice.
	context.no_cache = 1
	context.show_sidebar = 0
	token = frappe.form_dict.get("token")
	state, recipient, notice = board.by_token(token)
	context.state, context.token = state, token
	if state != "ok":
		context.message = board.WITHDRAWN if state == "withdrawn" else board.EXPIRED
		if state != "withdrawn":
			board.log_refused(token)
		frappe.local.response["http_status_code"] = 410 if state in ("expired", "withdrawn") else 404
	else:
		context.notice = board.view(recipient, notice, token=token)
	frappe.db.commit()  # the opening is recorded on a GET
	return context
