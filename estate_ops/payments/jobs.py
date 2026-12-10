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
RETENTION_DAYS = 365
REJECTED_RETENTION_DAYS = 90  # rejected (bad signature) events are noise after a quarter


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
	"""Called at the start of the 1st-of-month suspension job, so a payment Squad is still holding is recorded before units are judged."""
	for company in estates():
		if _on(company, "reconcile_enabled") and _on(company, "reconcile_before_suspension_run"):
			reconcile(company, everything=True, trigger="before the suspension run")


def reconcile(company: str, everything: bool = False, trigger: str = "scheduled") -> dict:
	"""One estate: read Squad's webhook error log first, then the open sessions (the re-query fallback)."""
	stats = {"posted": 0, "flagged": 0, "cleared": 0, "reversed": 0, "errors": 0, "squad": True, "truncated": 0}
	account_name = frappe.db.get_value("Estate Settings", company, "active_gateway_account")
	account = frappe.get_doc("Estate Payment Gateway", account_name) if account_name and frappe.db.get_value("Estate Payment Gateway", account_name, "enabled") else None
	if account:
		process_webhook_log([account], stats)
	cutoff = add_to_date(now_datetime(), minutes=-GRACE_MINUTES)
	filters = {"status": ["in", ["PENDING", "MISMATCH"]], "company": company}
	if not everything:
		filters["expires_at"] = ["<", cutoff]
	for name in frappe.get_all("Gateway Transaction", filters=filters, pluck="name"):
		frappe.db.savepoint("gateway_job")
		try:
			with as_gateway():  # the scheduler runs as Administrator; posting money runs as "Payment Gateway"
				_check(name)
			frappe.db.commit()
		except Exception:
			stats["errors"] += 1
			frappe.db.rollback(save_point="gateway_job")
			frappe.log_error(title="Gateway expiry check failed", message=f"{name}\n{frappe.get_traceback()}")
	from estate_ops.payments.squad import SquadAdapter

	result = f"{trigger}: {stats['posted']} posted, {stats['cleared']} already recorded, {stats['flagged']} flagged" + (f", {stats['reversed']} reversed, not re-posted" if stats["reversed"] else "") + (f", Squad's log has more than {SquadAdapter.LOG_MAX_PAGES * SquadAdapter.LOG_PAGE_SIZE} entries: only the first part was read" if stats.get("truncated") else "") + ("" if stats["squad"] else ", the payment gateway could not be reached") + (f", {stats['errors']} errors" if stats["errors"] else "")
	frappe.db.set_value("Estate Settings", company, {"last_reconcile_run": now_datetime(), "last_reconcile_result": result[:140]}, update_modified=False)
	frappe.db.commit()
	return stats


# -- primary: Squad's webhook error log ---------------------------------------------------------------------------

import re

KBE_REF = re.compile(r"KBE-[A-Z0-9]{1,16}-\d{14}-[a-z0-9]{5}")
LOG_SOURCE = "webhook log"


def _log_facts(entry: dict) -> dict:
	"""What a log entry says: Squad's reference, the KBE reference(s) found in the payload, amount (Decimal naira), status, sender."""
	payload = entry.get("payload") or {}
	refs = set()
	for key in ("merchant_reference", "customer_identifier", "transaction_reference", "remarks"):
		refs.update(KBE_REF.findall(str(payload.get(key) or "")))
	status = str(payload.get("transaction_status") or "").upper() or None  # not always present in an error-log payload
	amount = processing._amount(payload.get("principal_amount") if payload.get("principal_amount") not in (None, "") else payload.get("amount_received"))
	from estate_ops.payments.squad import _local_time

	return {"squad_ref": entry.get("squad_ref"), "kbe": sorted(refs), "amount": amount, "status": status,
		"sender_name": payload.get("sender_name") or None, "paid_at": _local_time(payload.get("transaction_date") or payload.get("date")), "payload": payload}


def process_webhook_log(accounts: list, stats: dict | None = None) -> dict:
	"""Read Squad's webhook error log. For each entry apply the rule (Gabriel, 29 Nov): post ONLY if Squad confirms
	success, the amount matches the session's expected amount exactly, the KBE reference matches exactly and nothing is already
	recorded for it; post through the same code path as the live webhook, then delete the entry from Squad's log (also when the
	duplicate check shows it is already recorded). Anything else: record nothing, KEEP the entry, tell the Estate Accountant (once)
	with both references."""
	stats = stats if stats is not None else {"posted": 0, "flagged": 0, "cleared": 0, "reversed": 0, "errors": 0, "squad": True, "truncated": 0}
	for account in accounts:
		adapter = get_adapter(account)
		try:
			entries = adapter.webhook_logs()
		except GatewayError:
			stats["squad"] = False
			continue  # Squad unreachable: the next run tries again; the entries stay in Squad's log
		if getattr(adapter, "log_truncated", False):
			stats["truncated"] = 1
			_warn_log_too_long(account)
		for entry in entries:
			frappe.db.savepoint("gateway_log")
			try:
				with as_gateway():
					outcome = _handle_log_entry(account, adapter, entry)
				frappe.db.commit()
				if outcome in stats:
					stats[outcome] += 1
			except Exception:
				stats["errors"] += 1
				frappe.db.rollback(save_point="gateway_log")
				frappe.log_error(title="Gateway webhook-log entry failed", message=f"{entry.get('squad_ref')}\n{frappe.get_traceback()}")
	return stats


def _handle_log_entry(account, adapter, entry: dict):
	facts = _log_facts(entry)
	squad_ref = facts["squad_ref"]
	if not squad_ref:
		return None
	reasons, txn = [], None
	if len(facts["kbe"]) != 1:
		reasons.append("no single KBE reference could be read from Squad's entry" if not facts["kbe"] else f"several KBE references in one entry ({', '.join(facts['kbe'])})")
	else:
		name = frappe.db.get_value("Gateway Transaction", {"our_ref": facts["kbe"][0], "gateway_account": account.name}, "name")
		if not name:
			reasons.append(f"no session with the KBE reference {facts['kbe'][0]}")
		else:
			txn = frappe.get_doc("Gateway Transaction", name)

	# Same payment already recorded (the webhook did get through): nothing to post, take it off Squad's list.
	if frappe.db.exists("Payment Entry", {"gateway_account": account.name, "gateway_reference": squad_ref, "docstatus": 1}):
		adapter.delete_webhook_log(squad_ref)
		return "cleared"
	if txn and txn.status not in processing.OPEN and not _already_recorded(txn):
		cancelled = _cancelled_entry(account, squad_ref)
		if cancelled:  # this very payment was posted and then cancelled on purpose (e.g. a sandbox test): never post it again, no alarm
			_note_reversed(account, adapter, txn, facts, cancelled)
			return "reversed"
	if txn:
		recorded = _already_recorded(txn)
		if recorded:
			reasons.append(f"a different payment for this transaction is already recorded ({recorded})")
		elif txn.status not in processing.OPEN:
			reasons.append(f"the session is already {txn.status}, so nothing was posted")
		if facts["status"] and facts["status"] != "SUCCESS":
			reasons.append(f"Squad's status is {facts['status']}, not SUCCESS")
		if facts["amount"] is None:
			reasons.append("Squad's entry carries no amount")
		elif abs(facts["amount"] - Decimal(str(txn.gross_amount))) >= Decimal("0.01"):
			reasons.append(f"the amount is ₦{facts['amount']} (expected ₦{txn.gross_amount})")
		if not reasons and not facts["status"]:
			# Squad success: the entry itself carries no status, so Squad's own verify call must show SUCCESS for this KBE reference
			try:
				rows = adapter.query_reference(txn.our_ref)
			except GatewayError:
				return None  # cannot confirm now: leave it, try again next run
			if not any(r["status"] == "SUCCESS" for r in rows):
				reasons.append("Squad's verify call does not show SUCCESS for this reference")
	if reasons:
		return "flagged" if _flag_log_entry(account, txn, facts, reasons) else None

	norm = {"reference": txn.our_ref, "gateway_ref": squad_ref, "status": "SUCCESS", "amount": facts["amount"], "sender_name": facts["sender_name"], "sender_bank": None, "paid_at": facts["paid_at"]}
	event = processing.record_event(account.name, norm, json.dumps({"source": LOG_SOURCE, "entry": entry}, default=str), LOG_SOURCE)
	processing.process_event(account, norm, event)  # the SAME path as the live webhook (commits the Payment Entry itself)
	if frappe.db.exists("Payment Entry", {"gateway_account": account.name, "gateway_reference": squad_ref, "docstatus": 1}):
		adapter.delete_webhook_log(squad_ref)  # only after the payment is posted and committed
		return "posted"
	return None


def _flag_log_entry(account, txn, facts: dict, reasons: list):
	"""Record nothing, keep Squad's entry, email the Estate Accountant once per entry (the Gateway Event is the memory)."""
	squad_ref = facts["squad_ref"]
	if frappe.db.exists("Gateway Event", {"source": LOG_SOURCE, "squad_transaction_ref": squad_ref, "process_result": ["like", "flagged%"]}):
		return False
	ours = txn.our_ref if txn else (", ".join(facts["kbe"]) or "none found")
	norm = {"reference": ours[:140], "gateway_ref": squad_ref, "status": facts["status"] or "UNKNOWN", "amount": facts["amount"]}
	event = processing.record_event(account.name, norm, json.dumps({"source": LOG_SOURCE, "payload": facts["payload"]}, default=str), LOG_SOURCE)
	frappe.db.set_value("Gateway Event", event, "process_result", ("flagged: " + "; ".join(dict.fromkeys(reasons)))[:140])
	if txn and txn.status in ("PENDING", "MISMATCH"):
		note = "Squad's webhook log shows a payment but nothing was posted: " + "; ".join(dict.fromkeys(reasons)) + "."
		processing.set_status(txn.name, "NEEDS_REVIEW", note[:140], retry_count=processing.MAX_RETRIES, last_error=note)
	esc = frappe.utils.escape_html
	amount = "no amount" if facts["amount"] is None else f"₦{facts['amount']}"
	body = (
		"<p>Squad's list of undelivered payments has an entry that was <b>not posted</b>. The entry is still on Squad's list. Please check it in the Squad dashboard.</p>"
		f"<p>Our reference (KBE): <b>{esc(ours)}</b><br>Squad's reference: <b>{esc(squad_ref)}</b><br>Squad's amount: {esc(amount)}"
		+ (f"; expected ₦{txn.gross_amount:,.2f} (session {esc(txn.name)}, unit {esc(str(txn.unit))})" if txn else "") + "</p>"
		f"<p>Why: {esc('; '.join(dict.fromkeys(reasons)))}.</p>"
	)
	recipients = accountant_emails()
	if recipients:
		frappe.sendmail(recipients=recipients, subject=f"Payment not posted, please check: {squad_ref}", message=body)
	else:
		gateway.email_system_managers(None, f"Payment not posted, please check: {squad_ref} (no Estate Accountant has an email)", body)
	return True


def _judge(txn, row: dict) -> list:
	"""Why a SUCCESS row from Squad may NOT be posted (empty list = every check passed)."""
	expected, amount = Decimal(str(txn.gross_amount)), row.get("amount")
	why = []
	if (row.get("reference") or "") != txn.our_ref:
		why.append(f"the KBE reference does not match (Squad returned {row.get('reference') or 'none'})")
	if amount is None:
		why.append("Squad's answer carries no amount to check")
	elif abs(amount - expected) >= Decimal("0.01"):
		why.append(f"the amount is ₦{amount} (expected ₦{expected})")
	return why


def _cancelled_entry(account, squad_ref):
	"""A cancelled Payment Entry that was posted for this Squad reference (and no live one)."""
	return frappe.db.get_value("Payment Entry", {"gateway_account": account.name, "gateway_reference": squad_ref, "docstatus": 2}, "name")


def _note_reversed(account, adapter, txn, facts: dict, cancelled: str):
	"""Quiet outcome: one Gateway Event as the memory ("reversed, not re-posted", with the full payload), no email, nothing posted;
	then Squad's entry is deleted so that reversed entries cannot fill the first page of the log and hide real missed payments."""
	squad_ref = facts["squad_ref"]
	if not frappe.db.exists("Gateway Event", {"source": LOG_SOURCE, "squad_transaction_ref": squad_ref, "process_result": ["like", "reversed%"]}):
		norm = {"reference": txn.our_ref, "gateway_ref": squad_ref, "status": facts["status"] or "UNKNOWN", "amount": facts["amount"]}
		event = processing.record_event(account.name, norm, json.dumps({"source": LOG_SOURCE, "payload": facts["payload"]}, default=str), LOG_SOURCE)  # commits
		frappe.db.set_value("Gateway Event", event, "process_result", f"reversed, not re-posted (cancelled {cancelled})"[:140])
		frappe.db.commit()  # the memory is safe before anything is deleted at Squad
	try:
		adapter.delete_webhook_log(squad_ref)
	except GatewayError:
		pass  # the next run tries again; the event above already exists


def _warn_log_too_long(account):
	"""Squad's log is longer than we are willing to read: tell the System Managers (at most once a day)."""
	key = f"gateway_log_too_long:{account.name}"
	if frappe.cache().get_value(key):
		return
	frappe.cache().set_value(key, 1, expires_in_sec=86400)
	gateway.email_system_managers(None, "Squad's webhook error log is very long",
		"<p>Squad's list of undelivered payments has more entries than the missed-payment check reads. Please clear it in the Squad dashboard.</p>")


def _already_recorded(txn):
	"""A payment recorded for this session. A CANCELLED Payment Entry is not a recorded payment."""
	live = txn.payment_entry and frappe.db.get_value("Payment Entry", {"name": txn.payment_entry, "docstatus": ["!=", 2]}, "name")
	return live or frappe.db.get_value(
		"Payment Entry", {"docstatus": ["!=", 2], "gateway_transaction": txn.name}, "name"
	) or frappe.db.get_value("Payment Entry", {"docstatus": ["!=", 2], "gateway_our_reference": txn.our_ref}, "name")


def _check(name: str):
	txn = frappe.get_doc("Gateway Transaction", name)
	account = frappe.get_doc("Estate Payment Gateway", txn.gateway_account)
	try:
		rows = get_adapter(account).query_reference(txn.our_ref)
	except GatewayError:
		return  # Squad unreachable: leave it for the next run rather than wrongly expiring a paid session
	successes = [r for r in rows if r["status"] == "SUCCESS"]
	if successes:
		# Fallback for a session that is not in Squad's webhook log: flag it, post nothing.
		recorded = _already_recorded(txn)
		if account.provider == "Paystack" and not recorded and len(successes) == 1 and not _judge(txn, successes[0]):
			# Paystack's verify answer carries the amount, so a missed webhook IS posted, under the same strict rules as Squad's webhook log:
			# confirmed success (status success, NGN, our reference), the exact amount, nothing already recorded; the same posting path.
			row = successes[0]
			norm = {"reference": txn.our_ref, "gateway_ref": row.get("gateway_ref"), "status": "SUCCESS", "amount": row.get("amount"), "sender_name": row.get("sender_name"), "sender_bank": None, "paid_at": row.get("paid_at")}
			event = processing.record_event(account.name, norm, json.dumps({"source": "query", "verify": {k: str(v) for k, v in row.items()}}), "query job")
			processing.process_event(account, norm, event)
			return
		# the Squad re-query NEVER posts (Gabriel, 29 Nov): its rows carry no amount. Only Squad's webhook log can post.
		reasons = []
		if recorded:
			reasons.append(f"a payment for this transaction is already recorded ({recorded})")
		if len(successes) > 1:
			reasons.append(f"{gateway_name(account)} shows {len(successes)} separate successful payments for this reference (possible double payment)")
		if account.provider != "Paystack":
			reasons.append("the re-query is not used to post automatically (no amount in its answer; waiting for the estate's decision)")
		for row in successes:
			reasons += _judge(txn, row)
		first = successes[0]
		already_told = frappe.db.exists("Gateway Event", {"source": "query job", "merchant_reference": txn.our_ref, "process_result": ["like", "flagged%"]})
		event = processing.record_event(account.name, {"reference": txn.our_ref, "gateway_ref": first.get("gateway_ref"), "status": "SUCCESS", "amount": first.get("amount")},
			json.dumps({"source": "query", "rows": [{k: str(v) for k, v in r.items()} for r in successes]}), "query job")
		frappe.db.set_value("Gateway Event", event, "process_result", ("flagged: " + "; ".join(dict.fromkeys(reasons)))[:140])
		note = "Squad shows a SUCCESS for this reference but nothing was posted: " + "; ".join(dict.fromkeys(reasons)) + ". Check it in the Squad dashboard."
		processing.set_status(name, "NEEDS_REVIEW", note[:140], retry_count=processing.MAX_RETRIES, last_error=note)  # not retried automatically: a person checks it in Squad
		if not already_told:  # one email per Squad entry / reference, however often the check runs
			_flag_accountant(txn, successes, reasons)
		return
	if get_datetime(frappe.db.get_value("Gateway Transaction", name, "expires_at")) >= add_to_date(now_datetime(), minutes=-GRACE_MINUTES):
		return  # not expired yet (a catch-up run): nothing found, leave it open
	frappe.db.sql("select status from `tabGateway Transaction` where name = %s for update", name)
	if frappe.db.get_value("Gateway Transaction", name, "status") in processing.OPEN[:2]:
		processing.set_status(name, "EXPIRED", "no payment found by the expiry check", resolved_on=now_datetime())


def gateway_name(account) -> str:
	from estate_ops.payments.providers import provider_label

	return provider_label(account.provider)


def accountant_emails() -> list:
	return frappe.db.sql_list(
		"""select distinct u.email from tabUser u join `tabHas Role` hr on hr.parent = u.name where hr.role = 'Estate Accountant'
		and hr.parenttype = 'User' and u.enabled = 1 and ifnull(u.email, '') != ''"""
	)


def _flag_accountant(txn, rows: list, reasons: list):
	"""One email, at once, to every Estate Accountant (a staff alert: it goes out whatever the notifications switch says)."""
	esc = frappe.utils.escape_html
	seen = ", ".join(dict.fromkeys(r.get("reference") or "none" for r in rows))
	amounts = ", ".join(dict.fromkeys("no amount" if r.get("amount") is None else f"₦{r['amount']}" for r in rows))
	body = (
		"<p>Squad says a payment was made for this session, but it was <b>not posted</b>. Please check it in the Squad dashboard.</p>"
		f"<p>Our reference (KBE): <b>{esc(txn.our_ref)}</b><br>Reference Squad returned: <b>{esc(seen)}</b><br>"
		f"Session: {esc(txn.name)}, unit {esc(str(txn.unit))}<br>Expected: ₦{txn.gross_amount:,.2f}; Squad's amount: {esc(amounts)}</p>"
		f"<p>Why: {esc('; '.join(dict.fromkeys(reasons)))}.</p>"
	)
	recipients = accountant_emails()
	if recipients:
		frappe.sendmail(recipients=recipients, subject=f"Payment not posted, please check: {txn.our_ref}", message=body)
	else:
		gateway.email_system_managers(txn.company, f"Payment not posted, please check: {txn.our_ref} (no Estate Accountant has an email)", body)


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
		recipients = accountant_emails()
		if recipients:
			frappe.sendmail(recipients=recipients, subject=f"Online payments: {len(expired)} expired unpaid, {len(open_)} open",
				message=f"<p>Expired unpaid (last 24 hours):</p><ul>{rows or '<li>none</li>'}</ul><p>Wrong amount or needing review:</p><ul>{rows2 or '<li>none</li>'}</ul>")


def purge_old_events():
	"""Raw webhook events are kept for 365 days (audit and disputes), then removed."""
	frappe.db.delete("Gateway Event", {"creation": ["<", add_to_date(now_datetime(), days=-RETENTION_DAYS)]})
	frappe.db.delete("Gateway Event", {"event_status": "REJECTED_SIGNATURE", "creation": ["<", add_to_date(now_datetime(), days=-REJECTED_RETENTION_DAYS)]})


@frappe.whitelist()
def update_reconcile_settings(company: str, reconcile_enabled, reconcile_interval_minutes, reconcile_on_startup_and_deploy, reconcile_before_suspension_run):
	"""The four missed-payment check switches, changed by a System Manager only (an Estate Manager can see them but not change them). Validated, saved and logged like any other change:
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
