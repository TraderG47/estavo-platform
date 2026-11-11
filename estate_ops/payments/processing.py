"""One code path for a payment arriving: the webhook, the missed-webhook query job and the retry
job all end up in `process_event` (design §4.2, §4.3).

Order of events, as v1 learned: verify the signature, record the raw event BEFORE processing (audit
and disputes), lock the session row, then decide. A wrong amount is MISMATCH (Squad's bank refunds the
payer) and the session stays open for a correct transfer. An exact SUCCESS posts one Payment Entry
against the invoices the payer chose, once only."""

import json
from decimal import Decimal

import frappe
from frappe.utils import add_to_date, flt, now_datetime, today

from estate_ops.payments import accounting, fees, gateway
from estate_ops.payments.providers import get_adapter

MAX_BODY = 10 * 1024
OPEN = ("PENDING", "MISMATCH", "NEEDS_REVIEW")
MAX_RETRIES = 5


# -- the endpoint's work ----------------------------------------------------------

UNVERIFIED_CAP_PER_HOUR = 200  # raw events stored for references we do not know, per hour (a flood cannot fill the database)


def handle_webhook(raw: bytes, signature: str, hint: str | None = None) -> tuple:
	"""(http status, detail). Used by the endpoint and by the mock test command.

	ONE permanent URL serves every gateway account (sandbox and live alike), so the account is never
	taken from the URL. `hint` (a stray `?account=`) is accepted and ignored: it is never trusted.
	* The session is found by its `merchant_reference` (our reference); the signature is verified with the
	  key of THE ACCOUNT THAT ISSUED THAT SESSION, whatever the estate's active account is now. A signature
	  made with any other account's key is refused.
	* An unknown reference: the raw event is stored, then verified against the key(s) of the active account(s).
	  Verified: acknowledged (so Squad stops retrying). Not verified: 401."""
	if len(raw) > MAX_BODY:
		return 413, "body too large"
	try:
		payload = json.loads(raw.decode("utf-8"))
	except Exception:
		return 400, "bad payload"
	if not isinstance(payload, dict):
		return 400, "bad payload"
	text = raw.decode("utf-8", "replace")
	reference = str(payload.get("merchant_reference") or "")
	issuer = frappe.db.get_value("Gateway Transaction", {"our_ref": reference}, "gateway_account") if reference else None

	if issuer:
		account = frappe.get_doc("Estate Payment Gateway", issuer)
		adapter = get_adapter(account)
		if not adapter.verify_webhook(payload, signature):
			frappe.log_error(title="Squad webhook: bad signature", message=f"ref={reference[:60]} (session issued by {issuer})")
			return 401, "bad signature"
		norm = adapter.parse_webhook(payload)
		return process_event(account, norm, record_event(account.name, norm, text, "webhook"))

	# Unknown reference: keep the raw event, then see whether an active account's key vouches for it.
	norm = {"reference": reference, "gateway_ref": str(payload.get("transaction_reference") or "") or None,
		"status": str(payload.get("transaction_status") or "UNKNOWN").upper(), "amount": _amount(payload.get("amount_received"))}
	event = store_unverified(norm, text)
	for account in active_accounts():
		if get_adapter(account).verify_webhook(payload, signature):
			if event:
				frappe.db.set_value("Gateway Event", event, {"gateway_account": account.name, "verified": 1, "process_result": "unknown reference"})
				frappe.db.commit()
			return 200, "unknown reference"  # ack so Squad stops retrying a reference that is not ours
	return 401, "bad signature"


def _amount(value):
	try:
		return Decimal(str(value).replace(",", "")) if value not in (None, "") else None
	except Exception:
		return None


def active_accounts() -> list:
	"""The gateway account(s) currently active in Estate Settings (enabled ones only)."""
	names = {n for n in frappe.get_all("Estate Settings", pluck="active_gateway_account") if n}
	return [frappe.get_doc("Estate Payment Gateway", n) for n in sorted(names) if frappe.db.get_value("Estate Payment Gateway", n, "enabled")]


def store_unverified(norm: dict, raw_text: str) -> str | None:
	"""Store the raw event of a reference we do not know, before verifying it (capped per hour)."""
	if frappe.db.count("Gateway Event", {"verified": 0, "creation": [">", add_to_date(now_datetime(), hours=-1)]}) >= UNVERIFIED_CAP_PER_HOUR:
		return None
	return record_event(None, norm, raw_text, "webhook", verified=0)


def record_event(account: str | None, norm: dict, raw_text: str, source: str, verified: int = 1) -> str:
	"""Store the event as received before anything else touches it."""
	event = frappe.get_doc(
		{
			"doctype": "Gateway Event", "gateway_account": account, "merchant_reference": norm["reference"], "verified": verified,
			"squad_transaction_ref": norm.get("gateway_ref"), "event_status": norm["status"],
			"amount_received": None if norm.get("amount") is None else str(norm["amount"]), "received_on": now_datetime(),
			"source": source, "raw_payload": raw_text,
		}
	).insert(ignore_permissions=True)
	frappe.db.commit()
	return event.name


def _result(event: str, text: str, processed: bool = False) -> None:
	frappe.db.set_value("Gateway Event", event, {"process_result": text, "processed": 1 if processed else 0})


def process_event(account, norm: dict, event: str | None) -> tuple:
	reference = norm["reference"]
	name = frappe.db.get_value("Gateway Transaction", {"our_ref": reference, "gateway_account": account.name}, "name")
	if not name:
		if event:
			_result(event, "unknown reference")
			frappe.db.commit()
		return 200, "unknown reference"  # ack so Squad stops retrying a reference that isn't ours
	status = frappe.db.sql("select status from `tabGateway Transaction` where name = %s for update", name)[0][0]
	if status not in OPEN:
		if event:
			_result(event, f"ignored: session is {status}")
			frappe.db.commit()
		return 200, "already resolved"
	txn = frappe.get_doc("Gateway Transaction", name)

	if norm["status"] == "MISMATCH":
		txn.db_set({"status": "MISMATCH", "mismatch_amount": flt(norm.get("amount")) or None})
		_finish(event, "mismatch recorded")
		return 200, "mismatch recorded"
	if norm["status"] != "SUCCESS":
		_finish(event, f"recorded ({norm['status']})")
		return 200, "recorded"

	expected = Decimal(str(txn.gross_amount))
	received = norm.get("amount")
	if received is None or abs(received - expected) >= Decimal("0.01"):  # exact match, no tolerance
		txn.db_set({"status": "MISMATCH", "mismatch_amount": flt(received) or None})
		_finish(event, "wrong amount: recorded, not posted")
		return 200, "mismatch recorded"
	duplicate = norm.get("gateway_ref") and frappe.db.exists(
		"Gateway Transaction", {"gateway_account": account.name, "squad_transaction_ref": norm["gateway_ref"], "name": ["!=", txn.name]}
	)
	if duplicate:
		_finish(event, "ignored: Squad reference already used by another session")
		return 200, "duplicate"
	if not _consistent(txn):
		_review(txn, event, "The session's amounts do not match its own fee settings (altered?).")
		return 500, "needs review"

	frappe.db.savepoint("gateway_post")
	try:
		entry = post_payment_entry(txn, account, norm.get("gateway_ref"))
	except Exception as e:
		frappe.db.rollback(save_point="gateway_post")  # undo a half-built Payment Entry, keep the stored event
		txn.reload()
		_review(txn, event, str(e)[:500])
		frappe.log_error(title="Gateway payment could not be posted", message=f"{txn.name}\n{frappe.get_traceback()}")
		return 500, "post failed"
	txn.db_set(
		{
			"status": "SUCCESS", "payment_entry": entry, "squad_transaction_ref": norm.get("gateway_ref"), "sender_name": norm.get("sender_name"),
			"resolved_on": now_datetime(), "last_error": None,
		}
	)
	_finish(event, f"posted {entry}", processed=True)
	return 200, "applied"


def _finish(event, text, processed=False):
	if event:
		_result(event, text, processed)
	frappe.db.commit()


def _consistent(txn) -> bool:
	"""Recompute the gross from the settings snapshot the session was issued with."""
	snapshot = json.loads(txn.settings_snapshot or "{}")
	if not snapshot:
		return False
	out = fees.compute_with(fees.to_kobo(txn.net_amount), snapshot)
	return out["gross"] == fees.to_kobo(txn.gross_amount) and out["base_fee"] == fees.to_kobo(txn.base_fee) and out["vat"] == fees.to_kobo(txn.fee_vat)


def _review(txn, event, error):
	retries = (txn.retry_count or 0) + 1
	txn.db_set({"status": "NEEDS_REVIEW", "last_error": error, "retry_count": retries})
	if event:
		_result(event, f"NEEDS_REVIEW: {error[:100]}")
	frappe.db.commit()
	if retries == MAX_RETRIES:
		gateway.email_system_managers(
			txn.company, f"Gateway payment needs attention: {txn.name}",
			f"<p>Squad confirmed a payment of {fees.to_naira(fees.to_kobo(txn.gross_amount))} for {txn.name} but it could not be posted after {MAX_RETRIES} tries.</p><p>{frappe.utils.escape_html(error[:300])}</p>",
		)


# -- posting --------------------------------------------------------------------

def post_payment_entry(txn, account, gateway_ref: str | None) -> str:
	"""One Payment Entry against the unit's billed Customer. The references are the invoices the payer
	chose; the remainder of the amount paid stays as unallocated credit. The surcharge and its VAT never
	reduce what the unit owes: they go to their own accounts as deductions."""
	reference = gateway_ref or txn.our_ref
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
		if not inv:
			continue
		take = min(fees.to_kobo(item["amount"]), fees.to_kobo(inv.outstanding_amount), net - allocated)  # it may have been paid meanwhile
		if take <= 0:
			continue
		allocated += take
		references.append(
			{"reference_doctype": "Sales Invoice", "reference_name": inv.name, "due_date": inv.due_date, "total_amount": inv.grand_total,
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
			"party": txn.customer, "mode_of_payment": accounting.mode_of_payment(account.environment),
			"paid_from": get_party_account("Customer", txn.customer, company), "paid_to": accts["clearing"],
			"paid_amount": flt(txn.gross_amount), "received_amount": flt(txn.gross_amount), "source_exchange_rate": 1, "target_exchange_rate": 1,
			"reference_no": reference, "reference_date": today(), "references": references, "deductions": deductions,
			"gateway_account": account.name, "gateway_environment": account.environment, "gateway_reference": reference,
			"gateway_transaction": txn.name, "gateway_payment_mode": txn.payment_mode,
		}
	)
	entry.flags.ignore_permissions = True
	entry.flags.skip_auto_allocate = True  # exactly the invoices the payer chose; the rest stays credit
	user = frappe.session.user
	frappe.set_user("Administrator")  # a webhook has no user; the Customer's receivable account needs one (as make_invoice)
	try:
		entry.insert()
		entry.submit()
	finally:
		frappe.set_user(user)
	return entry.name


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
	norm = get_adapter(account).parse_webhook(json.loads(row.raw_payload))
	return process_event(account, norm, row.name)
