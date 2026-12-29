"""One code path for a payment arriving: the webhook, the missed-webhook query job and the retry
job all end up in `process_event` (design §4.2, §4.3).

Order of events, as v1 learned: verify the signature, record the raw event BEFORE processing (audit
and disputes), lock the session row, then decide. A wrong amount is MISMATCH (flagged for the Finance Office) and the
session stays open. An exact SUCCESS posts one Payment Entry
against the invoices the payer chose, once only."""

import json
import re
from decimal import Decimal

import frappe
from frappe.utils import add_to_date, flt, getdate, now_datetime, today

from estate_ops.billing import transfers
from estate_ops.estate_ops.doctype.gateway_transaction.gateway_transaction import add_history
from estate_ops.payments import accounting, fees, gateway
from estate_ops.payments.service_user import as_gateway
from estate_ops.payments.providers import get_adapter

MAX_BODY = 10 * 1024
OPEN = ("PENDING", "MISMATCH", "NEEDS_REVIEW")
MAX_RETRIES = 5


# -- the endpoint's work ----------------------------------------------------------

REJECTED = "REJECTED_SIGNATURE"
REJECTED_STORE_CAP_PER_HOUR = 1000  # a flood cannot fill the database; the burst alert counts what was stored
ALERT_WHAT = "Webhook rejection alert"


# -- rejected webhooks ------------------------------------------------------------------------------------------

_KEY_LIKE = re.compile(r"(?:sandbox_)?(?:sk|rk)_[A-Za-z0-9_]{6,}|whsec_[A-Za-z0-9_]{6,}|[A-Za-z0-9+/=_]{40,}")  # key prefixes, and long unbroken tokens (hex signatures, base64, secrets)
_OUR_REF = re.compile(r"[A-Z]{3,4}-[A-Z0-9]{1,16}-\d{14}-[a-z0-9]{5}")


def scrub(text, limit: int = 500) -> str:
	"""Anything that could be a key or a signature is replaced before it is stored."""
	value = str(text or "")
	if _OUR_REF.fullmatch(value.strip()):
		return value.strip()
	return _KEY_LIKE.sub("[redacted]", value)[:limit]


def client_ip_of_request() -> str | None:
	return getattr(frappe.local, "request_ip", None)


def record_rejection(reference: str, raw_text: str, reason: str, client_ip: str | None = None, is_test: bool = False) -> str | None:
	"""Record a rejected webhook and, if this makes a burst, alert once. No Error Log entry."""
	if frappe.db.count("Gateway Event", {"event_status": REJECTED, "creation": [">", add_to_date(now_datetime(), hours=-1)]}) >= REJECTED_STORE_CAP_PER_HOUR:
		return None
	event = frappe.get_doc(
		{
			"doctype": "Gateway Event", "gateway_account": None, "merchant_reference": scrub(reference, 140) or None, "verified": 0, "event_status": REJECTED,
			"received_on": now_datetime(), "source": "webhook", "process_result": reason[:140], "client_ip": (client_ip or client_ip_of_request() or "")[:64] or None,
			"is_test": 1 if is_test else 0, "raw_payload": scrub(raw_text),  # an excerpt with anything key-like removed
		}
	).insert(ignore_permissions=True)
	frappe.db.commit()
	if not is_test:
		check_rejection_burst()
	return event.name


def rejection_threshold() -> int:
	values = [int(v) for v in frappe.get_all("Estate Settings", pluck="webhook_rejection_alert_threshold") if v not in (None, "")]
	return min(values) if values else 10


def check_rejection_burst() -> bool:
	"""More than the threshold of (non-test) rejections within an hour: one alert to the System Managers,
	at most one an hour. A staff alert, so it is sent whether or not the notifications switch is on."""
	since = add_to_date(now_datetime(), hours=-1)
	filters = {"event_status": REJECTED, "is_test": 0, "received_on": [">", since]}
	count, threshold = frappe.db.count("Gateway Event", filters), rejection_threshold()
	if count <= threshold:
		return False
	if frappe.db.exists("Gateway Change Log", {"what": ALERT_WHAT, "creation": [">", since]}):
		return False
	top = frappe.db.sql("select ifnull(client_ip, '(unknown)'), count(*) from `tabGateway Event` where event_status = %s and is_test = 0 and received_on > %s group by 1 order by 2 desc limit 5", (REJECTED, since))
	refs = frappe.get_all("Gateway Event", filters=filters, pluck="merchant_reference", order_by="received_on desc", limit=5)
	gateway.log_change(ALERT_WHAT, None, f"{count} in the last hour (threshold {threshold})", None, None, notify=False)
	body = (
		f"<p>{count} webhook(s) were rejected for a bad or missing signature in the last hour (alert threshold: {threshold}).</p>"
		f"<p>Top addresses: {frappe.utils.escape_html(', '.join(f'{ip} ({n})' for ip, n in top))}</p>"
		f"<p>Latest references: {frappe.utils.escape_html(', '.join(r or '(none)' for r in refs))}</p>"
		"<p>See Estate Settings &gt; Gateway Events, status REJECTED_SIGNATURE. No payment was posted. At most one alert is sent an hour.</p>"
	)
	gateway.email_system_managers(None, f"Payment events: {count} rejected in the last hour", body)
	return True


def active_accounts() -> list:
	"""The gateway account(s) currently active in Estate Settings (enabled ones only)."""
	names = {n for n in frappe.get_all("Estate Settings", pluck="active_gateway_account") if n}
	return [frappe.get_doc("Estate Payment Gateway", n) for n in sorted(names) if frappe.db.get_value("Estate Payment Gateway", n, "enabled")]


def _amount(value):
	try:
		return Decimal(str(value).replace(",", "")) if value not in (None, "") else None
	except Exception:
		return None


def record_event(account: str | None, norm: dict, raw_text: str, source: str, verified: int = 1, client_ip: str | None = None, event_type: str | None = None) -> str:
	"""Store the event as received before anything else touches it, with the caller's address (webhooks; the
	jobs that ask Paystack themselves have none)."""
	event = frappe.get_doc(
		{
			"doctype": "Gateway Event", "gateway_account": account, "merchant_reference": norm["reference"], "verified": verified,
			"squad_transaction_ref": norm.get("gateway_ref"), "event_status": norm["status"],
			"amount_received": None if norm.get("amount") is None else str(norm["amount"]), "received_on": now_datetime(),
			"source": source, "raw_payload": raw_text, "event_type": event_type, "client_ip": ((client_ip or (client_ip_of_request() if source == "webhook" else "") or "")[:64]) or None,
		}
	).insert(ignore_permissions=True)
	frappe.db.commit()
	return event.name


def _result(event: str, text: str, processed: bool = False) -> None:
	frappe.db.set_value("Gateway Event", event, {"process_result": text, "processed": 1 if processed else 0})


DEADLOCK_RETRIES = 3


def process_event(account, norm: dict, event: str | None) -> tuple:
	"""Work on one stored event. Two deliveries of one payment at once can deadlock in the database, which rolls the
	loser back: it is run again (the stored event was committed first), and then finds the session resolved."""
	import time

	for attempt in range(DEADLOCK_RETRIES):
		try:
			return _process_event(account, norm, event)
		except frappe.QueryDeadlockError:
			frappe.db.rollback()
			if attempt == DEADLOCK_RETRIES - 1:
				raise
			time.sleep(0.2 * (attempt + 1))


def _process_event(account, norm: dict, event: str | None) -> tuple:
	reference = norm["reference"]
	name = frappe.db.get_value("Gateway Transaction", {"our_ref": reference, "gateway_account": account.name}, "name")
	if not name:
		if event:
			_result(event, "unknown reference")
			frappe.db.commit()
		return 200, "unknown reference"  # acknowledged: a reference that isn't ours
	status = frappe.db.sql("select status from `tabGateway Transaction` where name = %s for update", name)[0][0]
	if status not in OPEN:
		if event:
			_result(event, f"ignored: session is {status}")
			frappe.db.commit()
		return 200, "already resolved"
	txn = frappe.get_doc("Gateway Transaction", name)

	if norm["status"] == "MISMATCH":
		set_status(txn, "MISMATCH", "Paystack reported a wrong amount", mismatch_amount=flt(norm.get("amount")) or None)
		_finish(event, "mismatch recorded")
		return 200, "mismatch recorded"
	if norm["status"] != "SUCCESS":
		_finish(event, f"recorded ({norm['status']})")
		return 200, "recorded"

	expected = Decimal(str(txn.gross_amount))
	received = norm.get("amount")
	if received is None or abs(received - expected) >= Decimal("0.01"):  # exact match, no tolerance
		set_status(txn, "MISMATCH", "wrong amount received: not posted", mismatch_amount=flt(received) or None)
		_finish(event, "wrong amount: recorded, not posted")
		return 200, "mismatch recorded"
	duplicate = norm.get("gateway_ref") and frappe.db.exists(
		"Gateway Transaction", {"gateway_account": account.name, "squad_transaction_ref": norm["gateway_ref"], "name": ["!=", txn.name]}
	)
	if duplicate:
		_finish(event, "ignored: Paystack reference already used by another session")
		return 200, "duplicate"
	if not _consistent(txn):
		_review(txn, event, "The session's amounts do not match its own fee settings (altered?).")
		return 500, "needs review"

	frappe.db.savepoint("gateway_post")
	try:
		entry = post_payment_entry(txn, account, norm.get("gateway_ref"), norm)
	except Exception as e:
		frappe.db.rollback(save_point="gateway_post")  # undo a half-built Payment Entry, keep the stored event
		txn.reload()
		_review(txn, event, str(e)[:500])
		frappe.log_error(title="Gateway payment could not be posted", message=f"{txn.name}\n{frappe.get_traceback()}")
		return 500, "post failed"
	set_status(
		txn, "SUCCESS", f"posted {entry}", payment_entry=entry, squad_transaction_ref=norm.get("gateway_ref"), sender_name=norm.get("sender_name"),
		sender_bank=norm.get("sender_bank"), resolved_on=now_datetime(), last_error=None,
	)
	_finish(event, f"posted {entry}", processed=True)
	try:
		accounting.book_shares(txn.name)  # Paystack's fee (and any Flexsource share) out of the settlement account
	except Exception:
		frappe.log_error(title="Paystack fee could not be booked", message=f"{txn.name}\n{frappe.get_traceback()}")
	return 200, "applied"


def set_status(txn, status: str, note: str | None = None, **fields) -> None:
	"""Change a session's status (a Gateway Transaction or its name) and stamp the change in its status history."""
	name = txn if isinstance(txn, str) else txn.name
	values = {"status": status, **fields}
	if isinstance(txn, str):
		frappe.db.set_value("Gateway Transaction", name, values)
	else:
		txn.db_set(values)
	add_history(name, status, note)


def _finish(event, text, processed=False):
	if event:
		_result(event, text, processed)
	frappe.db.commit()


def _consistent(txn) -> bool:
	"""Recompute the gross from the settings snapshot the session was issued with. A rent session carries no surcharge: its gross is its net and its fee and VAT are nothing."""
	if txn.purpose in accounting.RENT_PURPOSES:
		return fees.to_kobo(txn.gross_amount) == fees.to_kobo(txn.net_amount) and not fees.to_kobo(txn.base_fee) and not fees.to_kobo(txn.fee_vat)
	snapshot = json.loads(txn.settings_snapshot or "{}")
	if not snapshot:
		return False
	out = fees.compute_with(fees.to_kobo(txn.net_amount), snapshot)
	return out["gross"] == fees.to_kobo(txn.gross_amount) and out["base_fee"] == fees.to_kobo(txn.base_fee) and out["vat"] == fees.to_kobo(txn.fee_vat)


def _review(txn, event, error):
	retries = (txn.retry_count or 0) + 1
	set_status(txn, "NEEDS_REVIEW", error[:140], last_error=error, retry_count=retries)
	if event:
		_result(event, f"NEEDS_REVIEW: {error[:100]}")
	frappe.db.commit()
	if retries == MAX_RETRIES:
		gateway.email_system_managers(
			txn.company, f"Gateway payment needs attention: {txn.name}",
			f"<p>Paystack confirmed a payment of {fees.to_naira(fees.to_kobo(txn.gross_amount))} for {txn.name} but it could not be posted after {MAX_RETRIES} tries.</p><p>{frappe.utils.escape_html(error[:300])}</p>",
		)


# -- posting --------------------------------------------------------------------

def post_payment_entry(txn, account, gateway_ref: str | None, norm: dict | None = None) -> str:
	"""One Payment Entry against the unit's billed Customer. The references are the invoices the payer
	chose; the remainder of the amount paid stays as unallocated credit. The surcharge and its VAT never
	reduce what the unit owes: they go to their own accounts as deductions."""
	norm = norm or {}
	reference = gateway_ref or txn.our_ref
	paid_on = getdate(norm["paid_at"]) if norm.get("paid_at") else getdate(today())
	existing = frappe.db.get_value("Payment Entry", {"gateway_account": account.name, "gateway_reference": reference, "docstatus": ["!=", 2]}, "name")
	if existing:
		return existing
	from erpnext.accounts.party import get_party_account

	company = txn.company
	accts = accounting.ensure_for(company, account.name, account.environment)
	net = fees.to_kobo(txn.net_amount)
	references, allocated = [], 0
	for item in json.loads(txn.allocation or "[]"):
		inv = frappe.db.get_value(
			"Sales Invoice", {"name": item["invoice"], "customer": txn.customer, "docstatus": 1, "is_return": 0},
			["name", "due_date", "grand_total", "outstanding_amount"], as_dict=True,
		)
		doctype = "Sales Invoice"
		if not inv:
			inv = next((d for d in transfers.open_debts(txn.customer) if d.name == item["invoice"]), None)
			doctype = "Journal Entry"
		if not inv:
			continue
		take = min(fees.to_kobo(item["amount"]), fees.to_kobo(inv.outstanding_amount), net - allocated)  # it may have been paid meanwhile
		if take <= 0:
			continue
		allocated += take
		references.append(
			{"reference_doctype": doctype, "reference_name": inv.name, "due_date": inv.due_date, "total_amount": inv.grand_total,
			 "outstanding_amount": inv.outstanding_amount, "allocated_amount": fees.to_naira(take)}
		)
	cost_center = frappe.get_cached_value("Company", company, "cost_center")
	deductions = []
	if fees.to_kobo(txn.base_fee):
		deductions.append({"account": accts["recovered"], "cost_center": cost_center, "amount": -flt(txn.base_fee)})
	if fees.to_kobo(txn.fee_vat):
		deductions.append({"account": accts["vat"], "cost_center": cost_center, "amount": -flt(txn.fee_vat)})
	entry = frappe.get_doc(
		{
			"doctype": "Payment Entry", "payment_type": "Receive", "company": company, "posting_date": today(), "party_type": "Customer",
			"party": txn.customer, "mode_of_payment": accounting.mode_of_payment(account.environment, account.provider),
			"paid_from": get_party_account("Customer", txn.customer, company), "paid_to": accts["clearing"],
			"paid_amount": flt(txn.gross_amount), "received_amount": flt(txn.gross_amount), "source_exchange_rate": 1, "target_exchange_rate": 1,
			"reference_no": reference, "reference_date": paid_on, "references": references, "deductions": deductions,
			"gateway_account": account.name, "gateway_environment": account.environment, "gateway_reference": reference,
			"gateway_transaction": txn.name, "gateway_payment_mode": txn.payment_mode,
			"gateway_our_reference": txn.our_ref, "gateway_sender_name": norm.get("sender_name"), "gateway_sender_bank": norm.get("sender_bank"), "unit": txn.unit,
		}
	)
	entry.flags.ignore_permissions = True
	entry.flags.skip_auto_allocate = True  # exactly the invoices the payer chose; the rest stays credit
	entry.insert()  # runs as the "Payment Gateway" service user (service_user.as_gateway), never Administrator
	entry.submit()
	if txn.purpose in accounting.RENT_PURPOSES:
		accounting.book_rent_to_owner(txn, entry.name)  # the money went to the building's payee, not to the estate
	return entry.name


REFERENCE_REQUIRED_MODES = ("Bank Transfer", accounting.PAYSTACK_LIVE, accounting.PAYSTACK_TEST)


def payment_entry_reference_required(doc, method=None):
	"""A bank transfer or gateway payment must carry its transaction reference (Reference No), so it shows in the General
	Ledger, the Statement of Account and Bank Reconciliation. (before_validate: our message comes before ERPNext's.)"""
	if doc.get("party_type") == "Customer" and doc.get("payment_type") == "Receive" and doc.get("mode_of_payment"):
		mode_type = frappe.db.get_value("Mode of Payment", doc.mode_of_payment, "type")
		if (doc.mode_of_payment in REFERENCE_REQUIRED_MODES or mode_type == "Bank") and not (doc.get("reference_no") or "").strip():
			frappe.throw(f"Reference No is required for {doc.mode_of_payment}: enter the bank or Paystack transaction reference.", title="Reference No")


def payment_entry_validate(doc, method=None):
	"""A gateway payment is posted once: (gateway account, gateway reference) is unique."""
	if doc.get("gateway_account") and doc.get("gateway_reference"):
		other = frappe.db.get_value(
			"Payment Entry",
			{"gateway_account": doc.gateway_account, "gateway_reference": doc.gateway_reference, "docstatus": ["!=", 2], "name": ["!=", doc.name or ""]},
			"name",
		)
		if other:
			frappe.throw(f"This gateway payment is already posted as {other}.")


# -- retry from the stored event ------------------------------------------------------

def reprocess_from_stored_event(txn_name: str) -> tuple | None:
	"""Re-run a session that could not be posted, from the verified event we stored."""
	txn = frappe.get_doc("Gateway Transaction", txn_name)
	account = frappe.get_doc("Estate Payment Gateway", txn.gateway_account)
	row = frappe.db.get_value(
		"Gateway Event", {"merchant_reference": txn.our_ref, "gateway_account": account.name, "event_status": "SUCCESS", "processed": 0},
		["name", "raw_payload"], order_by="creation desc", as_dict=True,
	)
	if not row:
		return None
	adapter = get_adapter(account)
	payload = json.loads(row.raw_payload)
	if hasattr(adapter, "verify_transaction") and isinstance(payload.get("data"), dict):
		# Paystack: the money is only ever posted from the verify answer, never from the event's own claim
		from estate_ops.payments.providers import GatewayError

		try:
			norm = adapter.norm_from_verify(adapter.verify_transaction(txn.our_ref), txn.our_ref)
		except GatewayError:
			return None  # unreachable: the next retry tries again
	else:
		norm = adapter.parse_webhook(payload)
	return process_event(account, norm, row.name)
