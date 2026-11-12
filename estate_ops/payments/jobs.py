"""Scheduled work for payments (design §4.3): catch missed webhooks, retry unposted payments,
the Accountant's daily list, and the 365-day trim of raw webhook events."""

import json
from decimal import Decimal

import frappe
from frappe.utils import add_to_date, getdate, now_datetime

from estate_ops.payments import gateway, processing
from estate_ops.payments.providers import GatewayError, get_adapter
from estate_ops.payments.service_user import as_gateway

GRACE_MINUTES = 5
RETENTION_DAYS = 365
REJECTED_RETENTION_DAYS = 90  # rejected (bad signature) events are noise after a quarter


def expire_and_query():
	"""Every 10 minutes: a PENDING/MISMATCH session past its expiry + 5 minutes is checked against
	Squad's own record. A SUCCESS goes through the SAME code path as the webhook; otherwise it expires."""
	cutoff = add_to_date(now_datetime(), minutes=-GRACE_MINUTES)
	for name in frappe.get_all("Gateway Transaction", filters={"status": ["in", ["PENDING", "MISMATCH"]], "expires_at": ["<", cutoff]}, pluck="name"):
		frappe.db.savepoint("gateway_job")
		try:
			with as_gateway():  # the scheduler runs as Administrator; posting money runs as "Payment Gateway"
				_check(name)
			frappe.db.commit()
		except Exception:
			frappe.db.rollback(save_point="gateway_job")
			frappe.log_error(title="Gateway expiry check failed", message=f"{name}\n{frappe.get_traceback()}")


def _check(name: str):
	txn = frappe.get_doc("Gateway Transaction", name)
	account = frappe.get_doc("Estate Payment Gateway", txn.gateway_account)
	try:
		rows = get_adapter(account).query_reference(txn.our_ref)
	except GatewayError:
		return  # Squad unreachable: leave it for the next run rather than wrongly expiring a paid session
	success = next((r for r in rows if r["status"] == "SUCCESS"), None)
	if success:
		expected, amount = Decimal(str(txn.gross_amount)), success.get("amount")
		if amount is None or abs(amount - expected) >= Decimal("0.01"):
			# Never assume: Squad says SUCCESS but not for the amount we expect (or gives none). Post nothing.
			shown = "no amount" if amount is None else f"₦{amount}"
			processing.record_event(account.name, {"reference": txn.our_ref, "gateway_ref": success.get("gateway_ref"), "status": "SUCCESS", "amount": amount},
				json.dumps({"source": "query", "row": {k: str(v) for k, v in success.items()}}), "query job")
			note = f"Squad shows a SUCCESS for this reference with {shown} (expected ₦{expected}). Nothing was posted; check it in the Squad dashboard."
			processing.set_status(name, "NEEDS_REVIEW", note[:140], retry_count=processing.MAX_RETRIES, last_error=note)  # not retried automatically: a person checks it in Squad
			return
		norm = {"reference": txn.our_ref, "gateway_ref": success.get("gateway_ref"), "status": "SUCCESS", "sender_name": success.get("sender_name"),
			"sender_bank": success.get("sender_bank"), "paid_at": success.get("paid_at"), "amount": amount}
		event = processing.record_event(account.name, norm, json.dumps({"source": "query", "row": {k: str(v) for k, v in success.items()}}), "query job")
		processing.process_event(account, norm, event)
		return
	frappe.db.sql("select status from `tabGateway Transaction` where name = %s for update", name)
	if frappe.db.get_value("Gateway Transaction", name, "status") in processing.OPEN[:2]:
		processing.set_status(name, "EXPIRED", "no payment found by the expiry check", resolved_on=now_datetime())


def retry_unposted():
	"""Payments Squad confirmed but we could not post: retry from the stored event (dead-letter after 5 tries)."""
	for name in frappe.get_all("Gateway Transaction", filters={"status": "NEEDS_REVIEW", "retry_count": ["<", processing.MAX_RETRIES]}, pluck="name"):
		frappe.db.savepoint("gateway_job")
		try:
			with as_gateway():
				processing.reprocess_from_stored_event(name)
		except Exception:
			frappe.db.rollback(save_point="gateway_job")
			frappe.log_error(title="Gateway retry failed", message=f"{name}\n{frappe.get_traceback()}")


def daily_report():
	"""Estate Accountant: sessions that expired unpaid in the last 24 hours and any open MISMATCH/NEEDS_REVIEW."""
	for company in frappe.get_all("Gateway Transaction", pluck="company", distinct=True):
		if not company or not int(frappe.db.get_value("Estate Settings", company, "notifications_enabled") or 0):
			continue
		since = add_to_date(now_datetime(), hours=-24)
		expired = frappe.get_all("Gateway Transaction", filters={"company": company, "status": "EXPIRED", "resolved_on": [">=", since]},
			fields=["name", "unit", "customer", "gross_amount", "mismatch_amount"])
		open_ = frappe.get_all("Gateway Transaction", filters={"company": company, "status": ["in", ["MISMATCH", "NEEDS_REVIEW"]]},
			fields=["name", "unit", "customer", "gross_amount", "status", "mismatch_amount", "last_error"])
		if not expired and not open_:
			continue
		rows = "".join(f"<li>{frappe.utils.escape_html(r.name)}: {frappe.utils.escape_html(str(r.unit))}, ₦{r.gross_amount:,.2f}" + (f" (wrong amount received ₦{r.mismatch_amount:,.2f})" if r.get("mismatch_amount") else "") + "</li>" for r in expired)
		rows2 = "".join(f"<li>{frappe.utils.escape_html(r.name)} [{r.status}]: {frappe.utils.escape_html(str(r.unit))}, ₦{r.gross_amount:,.2f}" + (f" - {frappe.utils.escape_html(r.last_error[:200])}" if r.get("last_error") else "") + "</li>" for r in open_)
		recipients = frappe.db.sql_list(
			"""select distinct u.email from tabUser u join `tabHas Role` hr on hr.parent = u.name where hr.role = 'Estate Accountant'
			and hr.parenttype = 'User' and u.enabled = 1 and ifnull(u.email, '') != ''"""
		)
		if recipients:
			frappe.sendmail(recipients=recipients, subject=f"Online payments: {len(expired)} expired unpaid, {len(open_)} open",
				message=f"<p>Expired unpaid (last 24 hours):</p><ul>{rows or '<li>none</li>'}</ul><p>Wrong amount or needing review:</p><ul>{rows2 or '<li>none</li>'}</ul>")


def purge_old_events():
	"""Raw webhook events are kept for 365 days (audit and disputes), then removed."""
	frappe.db.delete("Gateway Event", {"creation": ["<", add_to_date(now_datetime(), days=-RETENTION_DAYS)]})
	frappe.db.delete("Gateway Event", {"event_status": "REJECTED_SIGNATURE", "creation": ["<", add_to_date(now_datetime(), days=-REJECTED_RETENTION_DAYS)]})
