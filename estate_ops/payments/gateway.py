"""Which gateway account and payment mode an estate uses, and who may see the Pay button."""

import frappe

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting

OFF, DEMO, LIVE = "Off", "Demo", "Live"
DEMO_BANNER = "DEMO - no real money"


def clamp(value, low, high):
	return max(low, min(high, int(value)))


def payment_mode(company: str) -> str:
	return get_setting(company, "payment_mode") or OFF


def active_account(company: str):
	"""The estate's active gateway account (a document) if it exists and is enabled."""
	name = get_setting(company, "active_gateway_account")
	if not name or not frappe.db.exists("Payment Gateway Account", name):
		return None
	account = frappe.get_doc("Payment Gateway Account", name)
	return account if account.enabled else None


def availability(company: str, user: str | None = None) -> dict:
	"""{available, mode, banner, account}: whether this user is offered the Pay button.
	Off: nobody. Demo: only the Demo testers, on a sandbox account. Live: every resident, on a live account."""
	user = user or frappe.session.user
	mode = payment_mode(company)
	out = {"available": False, "mode": mode, "banner": None, "account": None}
	if mode == OFF:
		return out
	account = active_account(company)
	if not account:
		return out
	if mode == DEMO:
		testers = {r.user for r in frappe.get_doc("Estate Settings", company).get("demo_testers")}
		if account.environment != "sandbox" or user == "Guest" or user not in testers:
			return out
		out["banner"] = DEMO_BANNER
	elif mode == LIVE and account.environment != "live":
		return out
	out.update(available=True, account=account.name)
	return out


def system_manager_emails() -> list:
	return frappe.db.sql_list(
		"""select distinct u.email from tabUser u join `tabHas Role` hr on hr.parent = u.name and hr.parenttype = 'User'
		where hr.role = 'System Manager' and u.enabled = 1 and u.user_type = 'System User' and u.name != 'Administrator' and ifnull(u.email, '') != ''"""
	)


def email_system_managers(company: str | None, subject: str, body: str) -> None:
	"""Tell the System Managers. Held back, like every automatic message, while the estate's
	notifications master switch is off (the change itself is always logged)."""
	if company:
		if not int(get_setting(company, "notifications_enabled") or 0):
			return
	elif not frappe.db.exists("Estate Settings", {"notifications_enabled": 1}):
		return  # a change to a gateway account itself: held back unless some estate has notifications on
	recipients = system_manager_emails()
	if recipients:
		frappe.sendmail(recipients=recipients, subject=subject, message=body)


def log_change(what: str, old=None, new=None, account: str | None = None, company: str | None = None, notify: bool = True) -> None:
	"""Append-only record of a payments change: who, when, what. Never a secret key."""
	frappe.get_doc(
		{"doctype": "Gateway Change Log", "changed_by": frappe.session.user, "what": what, "gateway_account": account, "company": company,
		 "old_value": None if old is None else str(old), "new_value": None if new is None else str(new)}
	).insert(ignore_permissions=True)
	if notify:
		detail = f"{what}" + (f": {old} -> {new}" if old is not None or new is not None else "")
		email_system_managers(
			company, f"Payments change: {what}",
			f"<p>{frappe.utils.escape_html(detail)}</p><p>Account: {frappe.utils.escape_html(account or '-')}<br>By: {frappe.utils.escape_html(frappe.session.user)}</p>",
		)
