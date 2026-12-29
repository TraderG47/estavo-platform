"""What the pay page calls. Every amount is re-validated on the server; the status endpoint
returns the status only (no amounts, no account numbers). A signed /p/<token> link or a logged-in
resident/landlord may use these; nothing else."""

import frappe
from frappe.utils import get_datetime, now_datetime

from estate_ops.payments import fees, gateway, sessions
from estate_ops.portal import accounts, link_log, paylink
from estate_ops.utils import system_user


def _resolve(customer, token, log=True):
	"""(customer, user-for-visibility). A token names one Customer; otherwise the logged-in user must own the account."""
	if token:
		who, state = paylink.read_token(token)
		if state != "ok":
			if log:
				link_log.pay_link(token, link_log.SUBMITTED)
			frappe.throw("This link has expired. Send PAY on WhatsApp for a new one.", frappe.PermissionError)
		return who, "Guest"
	if frappe.session.user == "Guest":
		frappe.throw("Please log in to pay online.", frappe.PermissionError)
	return accounts.require_account(customer)["customer"], frappe.session.user


def page_state(customer: str, token: str | None = None) -> dict:
	"""Everything the pay widget needs for one Customer: per unit, what can be paid (and none of it if
	online payment is off or this user is not offered it)."""
	user = "Guest" if token else frappe.session.user
	units, mode, banner, closed = [], gateway.OFF, None, None
	for unit in sessions.units_of(customer):
		block = sessions.pay_options(customer, unit)
		state = gateway.availability(block["company"], user, customer if token else None)
		if not state["available"]:
			closed = closed or (state["banner"] if state.get("closed") else None)
			continue
		mode, banner = state["mode"], state["banner"]
		if block["options"]:
			units.append(block)
	return {"available": bool(units), "mode": mode, "banner": banner, "units": units, "token": token,
	        "closed": None if units else closed}  # the platform text when online payment is closed by the licence


def _session_view(txn) -> dict:
	seconds = max(0, int((get_datetime(txn.expires_at) - now_datetime()).total_seconds()))
	return {
		"ref": txn.our_ref, "status": txn.status, "seconds_left": seconds, "unit": txn.unit,
		"account_number": txn.dva_account_number, "account_name": txn.dva_account_name, "bank": txn.dva_bank,
		"checkout_url": txn.get("checkout_url"),
		"net": txn.net_amount, "fee": fees.to_naira(fees.to_kobo(txn.base_fee) + fees.to_kobo(txn.fee_vat)), "base_fee": txn.base_fee, "vat": txn.fee_vat, "gross": txn.gross_amount,
		"banner": gateway.DEMO_BANNER if txn.payment_mode == gateway.DEMO else None,
	}


@frappe.whitelist(allow_guest=True)
def quote(unit, purpose, amount=None, customer=None, token=None):
	"""The breakdown for what the payer has chosen: amount being paid, processing fee, VAT on the fee, total to transfer."""
	who, _user = _resolve(customer, token)
	if unit not in sessions.units_of(who):
		frappe.throw("That unit isn't on this account.", frappe.PermissionError)
	net = sessions.amount_for(who, unit, purpose, amount)
	out = sessions.quote(frappe.db.get_value("Unit", unit, "company"), net, purpose)
	return {"net": out["net"], "base_fee": out["base_fee"], "vat": out["vat"], "fee": out["fee"], "gross": out["gross"]}


@frappe.whitelist(allow_guest=True, methods=["POST"])
def confirm(unit, purpose, amount=None, customer=None, token=None, method="transfer"):
	"""Issue (or reuse) one session for what the payer chose: a one-time transfer account (the default) or a card checkout."""
	who, user = _resolve(customer, token)
	if user != "Guest":  # a logged-in resident or landlord is already named
		return _session_view(sessions.start_session(who, unit, purpose, amount, user=user, method=method))
	with system_user.acting_as(system_user.LINK):
		return _session_view(sessions.start_session(who, unit, purpose, amount, user=user, method=method))


@frappe.whitelist(allow_guest=True)
def status(ref, customer=None, token=None):
	"""Polled every 5 seconds by the pay page: the status only."""
	who, _user = _resolve(customer, token, log=False)  # polled by the page, not a visitor's attempt
	row = frappe.db.get_value("Gateway Transaction", {"our_ref": ref, "customer": who}, ["status", "expires_at"], as_dict=True)
	if not row:
		return {"status": "unknown"}
	return {"status": row.status, "seconds_left": max(0, int((get_datetime(row.expires_at) - now_datetime()).total_seconds()))}


@frappe.whitelist(allow_guest=True)
def returned(ref, customer=None, token=None):
	"""The payer is back from Paystack's checkout: verify the payment now (through estavo-hooks) instead of waiting for the
	webhook, then answer with the status only. Posting follows the same strict rules as the missed-payment check."""
	from estate_ops.payments import jobs
	from estate_ops.payments.service_user import as_gateway

	who, _user = _resolve(customer, token, log=False)
	name = frappe.db.get_value("Gateway Transaction", {"our_ref": ref, "customer": who}, "name")
	if not name:
		return {"status": "unknown"}
	if frappe.db.get_value("Gateway Transaction", name, "status") in ("PENDING", "MISMATCH"):
		with as_gateway():
			try:
				jobs._check(name)
				frappe.db.commit()
			except Exception:
				frappe.db.rollback()
				frappe.log_error(title="Payment check on return from Paystack failed", message=f"{name}\n{frappe.get_traceback()}")
	return {"status": frappe.db.get_value("Gateway Transaction", name, "status")}
