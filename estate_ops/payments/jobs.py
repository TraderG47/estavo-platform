"""Scheduled work for payments (design §4.3): catch missed webhooks, retry unposted payments,
the Accountant's daily list, and the 365-day trim of raw webhook events."""

import json
from decimal import Decimal

import frappe
from frappe.utils import add_to_date, get_datetime, getdate, now_datetime

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting
from estate_ops.payments import gateway, processing
from estate_ops.payments.providers import GatewayError, get_adapter
from estate_ops.payments.service_user import as_gateway

GRACE_MINUTES = 5


SLACK_SECONDS = 60  # the job ticks every 5 minutes; an interval of 5 must not skip a tick because the last run took a few seconds
MIN_INTERVAL, MAX_INTERVAL = 5, 1440
OUTAGE_GAP_MINUTES = 30  # silent for longer than max(this, 3 intervals): the server was down or restarted


def _on(company: str, field: str) -> bool:
	return bool(int(get_setting(company, field) or 0))


def _interval(company: str) -> int:
	value = get_setting(company, "reconcile_interval_minutes")
	return min(MAX_INTERVAL, max(MIN_INTERVAL, int(value or 10)))


def estates() -> list:
	return frappe.get_all("Estate Settings", pluck="name")


def scheduled_reconcile():
	"""Every 5 minutes (the scheduler's fixed tick). Does nothing for an estate unless its master switch is on and at least
	its own interval has passed since the last run, so a changed interval applies at once, with no restart. If the job has
	been silent far longer than the interval (an outage or a restart) the run also looks at every open session."""
	for company in estates():
		if not _on(company, "reconcile_enabled"):
			continue
		interval, now = _interval(company), now_datetime()
		last = frappe.db.get_value("Estate Settings", company, "last_reconcile_run")
		if last and get_datetime(last) > add_to_date(now, minutes=-interval, seconds=SLACK_SECONDS):
			continue  # not due yet
		gap = max(OUTAGE_GAP_MINUTES, 3 * interval)
		after_outage = not last or get_datetime(last) < add_to_date(now, minutes=-gap)
		reconcile(company, everything=after_outage and _on(company, "reconcile_on_startup_and_deploy"), trigger="after a restart" if after_outage else "scheduled")


def expire_and_query():
	"""Run the check now for every estate that has it switched on (ignores the interval, never the master switch)."""
	for company in estates():
		if _on(company, "reconcile_enabled"):
			reconcile(company, everything=False, trigger="manual")


def reconcile_after_deploy():
	"""Straight after a deploy (after migrate, in the background): every open session, for estates that switched this on."""
	for company in estates():
		if _on(company, "reconcile_enabled") and _on(company, "reconcile_on_startup_and_deploy"):
			reconcile(company, everything=True, trigger="after a deploy")


def reconcile_before_suspension():
	"""Called at the start of the 1st-of-month suspension job, so a payment still unconfirmed is recorded before units are judged."""
	for company in estates():
		if _on(company, "reconcile_enabled") and _on(company, "reconcile_before_suspension_run"):
			reconcile(company, everything=True, trigger="before the suspension run")


def reconcile(company: str, everything: bool = False, trigger: str = "scheduled") -> dict:
	"""One estate: verify every open session that has expired (all open ones after an outage) through estavo-hooks."""
	stats = {"posted": 0, "flagged": 0, "cleared": 0, "errors": 0, "reachable": True}
	cutoff = add_to_date(now_datetime(), minutes=-GRACE_MINUTES)
	filters = {"status": ["in", ["PENDING", "MISMATCH"]], "company": company}
	if not everything:
		filters["expires_at"] = ["<", cutoff]
	for name in frappe.get_all("Gateway Transaction", filters=filters, pluck="name"):
		frappe.db.savepoint("gateway_job")
		try:
			with as_gateway():  # the scheduler runs as Administrator; posting money runs as "Payment Gateway"
				outcome = _check(name)
			if outcome == "unreachable":
				stats["reachable"] = False
			elif outcome in stats:
				stats[outcome] += 1
			frappe.db.commit()
		except Exception:
			stats["errors"] += 1
			frappe.db.rollback(save_point="gateway_job")
			frappe.log_error(title="Gateway expiry check failed", message=f"{name}\n{frappe.get_traceback()}")
	result = f"{trigger}: {stats['posted']} posted, {stats['cleared']} already recorded, {stats['flagged']} flagged" + ("" if stats["reachable"] else ", the payment gateway could not be reached") + (f", {stats['errors']} errors" if stats["errors"] else "")
	frappe.db.set_value("Estate Settings", company, {"last_reconcile_run": now_datetime(), "last_reconcile_result": result[:140]}, update_modified=False)
	frappe.db.commit()
	return stats


def _judge(txn, row: dict) -> list:
	"""Why a SUCCESS row from Paystack may NOT be posted (empty list = every check passed)."""
	expected, amount = Decimal(str(txn.gross_amount)), row.get("amount")
	why = []
	if (row.get("reference") or "") != txn.our_ref:
		why.append(f"the reference does not match (Paystack returned {row.get('reference') or 'none'})")
	if amount is None:
		why.append("Paystack's answer carries no amount to check")
	elif abs(amount - expected) >= Decimal("0.01"):
		why.append(f"the amount is ₦{amount} (expected ₦{expected})")
	return why


def _already_recorded(txn):
	"""A payment recorded for this session. A CANCELLED Payment Entry is not a recorded payment."""
	live = txn.payment_entry and frappe.db.get_value("Payment Entry", {"name": txn.payment_entry, "docstatus": ["!=", 2]}, "name")
	return live or frappe.db.get_value(
		"Payment Entry", {"docstatus": ["!=", 2], "gateway_transaction": txn.name}, "name"
	) or frappe.db.get_value("Payment Entry", {"docstatus": ["!=", 2], "gateway_our_reference": txn.our_ref}, "name")


def _check(name: str) -> str | None:
	"""Verify one open session. Paystack's verify answer carries the amount, so a missed webhook IS posted, under strict rules:
	confirmed success (status success, NGN, our reference), the exact amount, nothing already recorded; the same posting path
	as the webhook. Anything else is flagged for a person, never posted."""
	txn = frappe.get_doc("Gateway Transaction", name)
	account = frappe.get_doc("Estate Payment Gateway", txn.gateway_account)
	try:
		rows = get_adapter(account).query_reference(txn.our_ref)
	except GatewayError:
		return "unreachable"  # unreachable: leave it for the next run rather than wrongly expiring a paid session
	successes = [r for r in rows if r["status"] == "SUCCESS"]
	if successes:
		recorded = _already_recorded(txn)
		if not recorded and len(successes) == 1 and not _judge(txn, successes[0]):
			row = successes[0]
			norm = {"reference": txn.our_ref, "gateway_ref": row.get("gateway_ref"), "status": "SUCCESS", "amount": row.get("amount"), "sender_name": row.get("sender_name"), "sender_bank": None, "paid_at": row.get("paid_at")}
			event = processing.record_event(account.name, norm, json.dumps({"source": "query", "verify": {k: str(v) for k, v in row.items()}}), "query job")
			processing.process_event(account, norm, event)
			return "posted"
		if recorded and len(successes) == 1:
			return "cleared"
		reasons = []
		if recorded:
			reasons.append(f"a payment for this transaction is already recorded ({recorded})")
		if len(successes) > 1:
			reasons.append(f"{gateway_name(account)} shows {len(successes)} separate successful payments for this reference (possible double payment)")
		for row in successes:
			reasons += _judge(txn, row)
		first = successes[0]
		already_told = frappe.db.exists("Gateway Event", {"source": "query job", "merchant_reference": txn.our_ref, "process_result": ["like", "flagged%"]})
		event = processing.record_event(account.name, {"reference": txn.our_ref, "gateway_ref": first.get("gateway_ref"), "status": "SUCCESS", "amount": first.get("amount")},
			json.dumps({"source": "query", "rows": [{k: str(v) for k, v in r.items()} for r in successes]}), "query job")
		frappe.db.set_value("Gateway Event", event, "process_result", ("flagged: " + "; ".join(dict.fromkeys(reasons)))[:140])
		note = "Paystack shows a SUCCESS for this reference but nothing was posted: " + "; ".join(dict.fromkeys(reasons)) + ". Check it in the Paystack dashboard."
		processing.set_status(name, "NEEDS_REVIEW", note[:140], retry_count=processing.MAX_RETRIES, last_error=note)  # a person checks it
		if not already_told:  # one email per reference, however often the check runs
			_flag_accountant(txn, successes, reasons)
		return "flagged"
	if get_datetime(frappe.db.get_value("Gateway Transaction", name, "expires_at")) >= add_to_date(now_datetime(), minutes=-GRACE_MINUTES):
		return None  # not expired yet (a catch-up run): nothing found, leave it open
	frappe.db.sql("select status from `tabGateway Transaction` where name = %s for update", name)
	if frappe.db.get_value("Gateway Transaction", name, "status") in processing.OPEN[:2]:
		processing.set_status(name, "EXPIRED", "no payment found by the expiry check", resolved_on=now_datetime())
	return None


def gateway_name(account) -> str:
	from estate_ops.payments.providers import provider_label

	return provider_label(account.provider)


def accountant_emails() -> list:
	return frappe.db.sql_list(
		"""select distinct u.email from tabUser u join `tabHas Role` hr on hr.parent = u.name where hr.role = 'Finance Office'
		and hr.parenttype = 'User' and u.enabled = 1 and ifnull(u.email, '') != ''"""
	)


def _flag_accountant(txn, rows: list, reasons: list):
	"""One email, at once, to every Finance Office (a staff alert: it goes out whatever the notifications switch says)."""
	esc = frappe.utils.escape_html
	seen = ", ".join(dict.fromkeys(r.get("reference") or "none" for r in rows))
	amounts = ", ".join(dict.fromkeys("no amount" if r.get("amount") is None else f"₦{r['amount']}" for r in rows))
	body = (
		"<p>Paystack says a payment was made for this session, but it was <b>not posted</b>. Please check it in the Paystack dashboard.</p>"
		f"<p>Our reference: <b>{esc(txn.our_ref)}</b><br>Reference Paystack returned: <b>{esc(seen)}</b><br>"
		f"Session: {esc(txn.name)}, unit {esc(str(txn.unit))}<br>Expected: ₦{txn.gross_amount:,.2f}; Paystack's amount: {esc(amounts)}</p>"
		f"<p>Why: {esc('; '.join(dict.fromkeys(reasons)))}.</p>"
	)
	recipients = accountant_emails()
	if recipients:
		frappe.sendmail(recipients=recipients, subject=f"Payment not posted, please check: {txn.our_ref}", message=body)
	else:
		gateway.email_system_managers(txn.company, f"Payment not posted, please check: {txn.our_ref} (no Finance Office has an email)", body)


def retry_unposted():
	"""Payments Paystack confirmed but we could not post: retry from the stored event (dead-letter after 5 tries)."""
	for name in frappe.get_all("Gateway Transaction", filters={"status": "NEEDS_REVIEW", "retry_count": ["<", processing.MAX_RETRIES]}, pluck="name"):
		frappe.db.savepoint("gateway_job")
		try:
			with as_gateway():
				processing.reprocess_from_stored_event(name)
		except Exception:
			frappe.db.rollback(save_point="gateway_job")
			frappe.log_error(title="Gateway retry failed", message=f"{name}\n{frappe.get_traceback()}")


def daily_report():
	"""Finance Office: sessions that expired unpaid in the last 24 hours and any open MISMATCH/NEEDS_REVIEW."""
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
		recipients = accountant_emails()
		if recipients:
			frappe.sendmail(recipients=recipients, subject=f"Online payments: {len(expired)} expired unpaid, {len(open_)} open",
				message=f"<p>Expired unpaid (last 24 hours):</p><ul>{rows or '<li>none</li>'}</ul><p>Wrong amount or needing review:</p><ul>{rows2 or '<li>none</li>'}</ul>")


@frappe.whitelist()
def update_reconcile_settings(company: str, reconcile_enabled, reconcile_interval_minutes, reconcile_on_startup_and_deploy, reconcile_before_suspension_run):
	"""The four missed-payment check switches, changed by a System Manager only (an Estate Administrator can see them but not change them). Validated, saved and logged like any other change:
	the Gateway Change Log row carries who and when."""
	if "System Manager" not in frappe.get_roles():
		frappe.throw("Only a System Manager can change the missed-payment checks.", frappe.PermissionError)
	frappe.has_permission("Estate Settings", "read", company, throw=True)
	doc = frappe.get_doc("Estate Settings", company)
	doc.reconcile_enabled = 1 if int(reconcile_enabled or 0) else 0
	doc.reconcile_interval_minutes = int(reconcile_interval_minutes)
	doc.reconcile_on_startup_and_deploy = 1 if int(reconcile_on_startup_and_deploy or 0) else 0
	doc.reconcile_before_suspension_run = 1 if int(reconcile_before_suspension_run or 0) else 0
	doc.flags.ignore_permissions = True  # the rights were checked above; nothing else on the form can change this way
	doc.save()
	return {"enabled": doc.reconcile_enabled, "interval": doc.reconcile_interval_minutes}
