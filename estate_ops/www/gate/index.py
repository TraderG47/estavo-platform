import frappe

from estate_ops.access import gates, guard_keys, qr
from estate_ops.access.gate import GATE_ROLES
from estate_ops.utils import lifecycle

no_cache = 1


def get_context(context):
	context.no_cache = 1
	context.key_login = guard_keys.any_enabled()
	context.shift_ended = False
	if frappe.session.user == "Guest":
		if not context.key_login:
			frappe.local.flags.redirect_location = "/login?redirect-to=/gate"
			raise frappe.Redirect
		context.logged_out = True
		context.shift_ended = bool(getattr(frappe.local, "request", None) and frappe.request.cookies.get("estate_shift_ended"))
		context.shift_ended_message = guard_keys.SHIFT_ENDED
		return context
	context.logged_out = False
	from estate_ops.licensing import core, enforce

	context.manual_gate = enforce.gate_manual()  # licence on hold: codes are not checked (spec 9.2)
	context.manual_text = core.MANUAL_GATE_TEXT
	roles = set(frappe.get_roles())
	if not GATE_ROLES & roles:
		frappe.throw("The gate page is for the Security Gate role.", frappe.PermissionError)

	user = frappe.session.user
	company = gates.guard_company(user)
	companies = [company] if company else frappe.get_all("Estate Settings", pluck="name")
	context.show_exits = any(lifecycle.is_enabled(c, "enable_gate_exit_check") for c in companies)
	# every QR feature follows the estate's one switch, read on every load
	context.qr_on = any(qr.enabled(c) for c in companies)
	context.estate_codes = [a for a in (frappe.db.get_value("Company", c, "abbr") for c in companies) if a]

	name = frappe.db.get_value("User", user, "full_name") or user
	session = guard_keys.session_for_sid(user)
	if session and not session.ended_on:
		context.banner = "key"
		context.who = guard_keys.label(frappe.db.get_value("Gate Guard", session.guard, "full_name"))
		context.until = frappe.utils.format_datetime(session.ends_on, "d MMM, h:mm a")
	elif roles - {"Security Gate"} & (GATE_ROLES - {"Security Gate"}):
		context.banner, context.who = "staff", name
	else:
		context.banner, context.who = "password", name
	context.hand_over = context.banner != "password" and any(guard_keys.enabled(c) for c in companies)
	return context
