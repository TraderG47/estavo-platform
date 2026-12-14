"""The key login endpoints of /gate (browser addendum §3.5)."""

import frappe
from frappe import _

from estate_ops.access import guard_keys


@frappe.whitelist(allow_guest=True, methods=["POST"])
def redeem_key(key: str = "", device: str = "") -> dict:
	"""Log in with a one-time key, from the key dialog or as a hand-over. The key travels in the request body only."""
	if not guard_keys.any_enabled():
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	request = frappe.local.request
	return guard_keys.redeem(key, device, frappe.local.request_ip, request.headers.get("User-Agent", "") if request else "")


@frappe.whitelist(methods=["POST"])
def end_shift() -> dict:
	row = guard_keys.session_for_sid(frappe.session.user)
	if not row or row.ended_on:
		frappe.throw(_("No shift is running on this phone."))
	guard_keys.end_session(row.name, "End shift", by=frappe.session.user)
	frappe.local.login_manager.logout()
	frappe.db.commit()
	return {"ok": True}
