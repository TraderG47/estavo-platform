"""Which gateway account and payment mode an estate uses, and who may see the Pay button."""

import frappe

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting

OFF, DEMO, LIVE = "Off", "Demo", "Live"
DEMO_BANNER = "DEMO - no real money"


# The transfer window each provider can honour, in minutes. Squad's minimum is 15 (the code and Estate Settings have always used 15,
# not the 5 first written in the design); Paystack allows 15 minutes to 8 hours.
WINDOW_MINUTES = {"Squad": (15, 1440), "Paystack": (15, 480)}


def clamp(value, low, high):
	return max(low, min(high, int(value)))


def window_limits(provider: str | None) -> tuple:
	return WINDOW_MINUTES.get(provider or "Squad", WINDOW_MINUTES["Squad"])


def config_for(account) -> dict:
	"""Everything one gateway account is configured with, in one shape, for either provider (a document or its name). Secrets are
	reported only as set / not set, never their value. Used to show, and to test, that switching the active gateway
	changes which account is used and loses none of the other account's settings."""
	doc = frappe.get_doc("Estate Payment Gateway", account) if isinstance(account, str) else account
	schedule = {f: doc.get(f) for f in ("own_fee_schedule", "fee_percent", "fee_flat", "fee_flat_waived_below", "fee_cap", "fee_vat_enabled", "fee_vat_percent")}
	return {
		"name": doc.name, "label": doc.account_name, "provider": doc.provider, "environment": doc.environment, "enabled": int(doc.enabled or 0), "mock_mode": int(doc.mock_mode or 0),
		"secret_key_set": bool(doc.get_password("secret_key", raise_exception=False)), "webhook_secret_set": bool(doc.get_password("webhook_signing_secret", raise_exception=False)),
		"fee_schedule": schedule, "transfer_window_minutes": window_limits(doc.provider), "webhook_url": doc.webhook_url,
		"pool": {"target": int(doc.target_pool_size or 0), "created": int(doc.pool_accounts_created or 0)} if doc.provider == "Squad" else None,
		"companies": sorted(r.company for r in doc.companies), "clearing_accounts": sorted(r.clearing_account for r in doc.companies if r.clearing_account),
	}


def payment_mode(company: str) -> str:
	return get_setting(company, "payment_mode") or OFF


def active_account(company: str):
	"""The estate's active gateway account (a document) if it exists and is enabled."""
	name = get_setting(company, "active_gateway_account")
	if not name or not frappe.db.exists("Estate Payment Gateway", name):
		return None
	account = frappe.get_doc("Estate Payment Gateway", name)
	return account if account.enabled else None


def linked_to_a_tester(customer: str, testers) -> bool:
	"""True if the Customer is on the account of any Demo tester (the tester's own resident or landlord account)."""
	from estate_ops.portal import accounts

	return any(customer in {a["customer"] for a in accounts.accounts_for_user(u)} for u in testers)


def availability(company: str, user: str | None = None, customer: str | None = None) -> dict:
	"""{available, mode, banner, account}: whether this user is offered the Pay button.
	Off: nobody. Demo: only the Demo testers on a sandbox account; a /p/<token> link (a Guest) shows Pay
	only when the link's Customer is linked to a Demo tester. Live: every resident, on a live account."""
	user = user or frappe.session.user
	mode = payment_mode(company)
	out = {"available": False, "mode": mode, "banner": None, "account": None}
	if mode == OFF:
		return out
	from estate_ops.licensing import core, enforce

	if not enforce.payments_open():  # ESTAVO licence: payment cut-off from E - 7 (spec 9.2)
		out.update(banner=core.PAYMENTS_CLOSED_TEXT, closed=True)
		return out
	account = active_account(company)
	if not account:
		return out
	if mode == DEMO:
		testers = {r.user for r in frappe.get_doc("Estate Settings", company).get("demo_testers")}
		if account.environment != "sandbox":
			return out
		if user == "Guest":
			if not (customer and linked_to_a_tester(customer, testers)):
				return out
		elif user not in testers:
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
	"""Security and admin alerts to the System Managers (key, environment, mode and active-account
	changes, dead-letter payments). These are staff-only, so they go out whether or not the estate's
	notifications master switch is on; messages to residents still follow the switch."""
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
