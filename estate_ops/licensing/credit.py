"""The prepaid subscription credit as the site sees it (licence wallet spec sections 3, 4 and 8).

estavo-hooks holds the credit. Every hour (and on demand) the site asks it for the balance and keeps the answer for a few days; the licence
state is computed from that answer (core.apply_credit: awaiting prepayment, grace, hold). If hooks cannot be reached the last answer stays,
and with none the site is never held: a platform fault must not stop an estate. When hooks has asked the client for a top-up (the 20th's
job), its Finance Office and President and the Master are told once for that month."""

import json

import frappe

from estate_ops.licensing import api

TTL = 3 * 24 * 3600  # an answer older than this is dropped (the hourly job renews it)
NOTIFIED = "estavo_topup_notified"  # the month whose request was last announced, kept in the site config


def snapshot() -> dict | None:
	return frappe.cache.get_value(api.CREDIT_KEY)


def refresh() -> dict | None:
	"""Ask estavo-hooks and keep the answer. Returns it, or None when hooks could not be reached (the last answer stays)."""
	from estate_ops.payments import hooks_client

	if not (api.payload() or {}).get("terms"):
		return None  # a licence from before plans has no credit
	try:
		out = hooks_client.call("GET", "/v1/wallet")
	except hooks_client.HooksError:
		frappe.log_error(title="The licence credit could not be read from estavo-hooks")
		return None
	snap = {k: out.get(k) for k in ("plan", "environment", "balance", "activated", "negative_since", "expected_monthly_charge", "target_balance",
	                                "required_prepayment", "prepaid", "topup_request")}
	frappe.cache.set_value(api.CREDIT_KEY, snap, expires_in_sec=TTL)
	api.clear_cache()
	announce_topup(snap)
	return snap


def staff_recipients() -> list:
	users = {u for role in ("Finance Office", "Estate President") for u in frappe.get_all("Has Role", filters={"role": role, "parenttype": "User"}, pluck="parent")}
	return sorted(u for u in users if u not in ("Administrator", "Guest") and frappe.db.get_value("User", u, "enabled"))


def announce_topup(snap: dict):
	"""Once per month: the client's staff are asked for the gap (an e-mail and a notice on the desk); the Master hears of it in the log."""
	from frappe.installer import update_site_config

	from estate_ops import master
	from estate_ops.licensing import enforce

	req = (snap or {}).get("topup_request")
	if not req or frappe.conf.get(NOTIFIED) == req["period"]:
		return
	update_site_config(NOTIFIED, req["period"])
	gap = f"₦{req['gap']:,.2f}"
	subject = "Please top up your ESTAVO prepaid subscription credit"
	body = (f"Your prepaid subscription credit will not cover next month by {gap}. Please add {gap} before the 1st so that nothing is paused. "
	        "Online payments from residents refill most of it automatically; this is only the part they did not cover. "
	        "To top up, contact Flexsource.")
	master.log_action("Top-up requested", target=req["period"], reason=body, details=json.dumps({"gap": req["gap"]}))
	users = staff_recipients()
	for user in users:  # the notice on the desk
		frappe.get_doc({"doctype": "Notification Log", "for_user": user, "type": "Alert", "subject": subject, "email_content": body}).insert(ignore_permissions=True)
	emails = [e for e in (frappe.db.get_value("User", u, "email") for u in users) if e and not e.endswith(".example")]
	if emails and not enforce.notices_stopped():
		from estate_ops import mailsetup

		frappe.sendmail(recipients=emails, sender=mailsetup.sender("billing"), subject=subject, message=body)


def hourly():
	refresh()
