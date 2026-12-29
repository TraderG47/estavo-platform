"""Paystack, through estavo-hooks (spec 4.1, 6): the site never holds the Paystack key. A payment is initialised by
estavo-hooks with the tenant's subaccount and Flexsource's share (`transaction_charge`), the payer completes it on
Paystack's checkout, and Paystack's events reach the site forwarded and signed by estavo-hooks (hooks_client.event).
Verification goes through estavo-hooks too, which records both shares from `fees_split`.

Mock mode (demo and tests) answers locally and never touches the network: a fake session, and the verify answers set in
MOCK_VERIFY."""

import json
import zlib
from datetime import timedelta
from decimal import Decimal, InvalidOperation

import frappe
import requests
from frappe.utils import now_datetime

from estate_ops.payments.providers import GatewayAdapter, GatewayError

MIN_SECONDS, MAX_SECONDS = 15 * 60, 8 * 3600
PAYSTACK_IPS = ("52.31.139.75", "52.49.173.169", "52.214.14.220")
MOCK_VERIFY: dict = {}  # tests and the bench command: {reference: Paystack's `data` object for /transaction/verify}
MOCK_ERRORS: dict = {}  # tests: {endpoint label: HTTP status} to simulate a refused call
SUCCESS_EVENT, FAILED_EVENT, REJECTED_EVENT = "charge.success", "charge.failed", "bank.transfer.rejected"
PROCESSED_EVENTS = (SUCCESS_EVENT, FAILED_EVENT, REJECTED_EVENT)


class PaystackAdapter(GatewayAdapter):
	def __init__(self, account):
		self.account = account
		self.environment = account.environment
		self.mock = bool(account.mock_mode)
		self.last_raw = None  # the last decoded JSON answer (for reporting the response shape; it never holds our key)

	# -- the interface -------------------------------------------------------
	def create_transfer_session(self, amount_kobo: int, duration_seconds: int, reference: str, email: str, metadata: dict | None = None,
	                            method: str = "transfer") -> dict:
		seconds = max(MIN_SECONDS, min(MAX_SECONDS, int(duration_seconds)))
		if self.mock:
			return {
				"account_number": "9100" + str(abs(zlib.crc32(reference.encode())))[:6].zfill(6),
				"account_name": "ESTAVO (MOCK)",
				"bank": "Test Bank (Mock, no Paystack call)",
				"expected_amount": f"{Decimal(amount_kobo) / 100:.2f}",
				"expires_at": (now_datetime() + timedelta(seconds=seconds)).isoformat(),
			}
		from estate_ops.payments import hooks_client

		meta = dict(metadata or {})
		payee_building, rent_kobo = meta.pop("payee_building", None), meta.pop("rent_kobo", None)  # a RENT payment: the building, not an account (estavo-hooks holds the payee)
		ours = now_datetime() + timedelta(seconds=seconds)  # in the site's time zone
		body = {"reference": reference, "amount_kobo": int(amount_kobo), "email": email, "metadata": meta,
		        "account_environment": self.environment, "flexsource_fee_kobo": int(meta.pop("flexsource_fee_kobo", 0) or 0)}
		if payee_building:
			body.update(payee_building=payee_building, rent_kobo=int(rent_kobo or 0))
		callback = meta.pop("callback_url", None)
		if method == "card":  # Paystack's hosted checkout, cards only (bank transfer is the other button)
			try:
				out = hooks_client.call("POST", "/v1/initialize", dict(body, callback_url=callback, channels=["card"]))
			except hooks_client.HooksError as e:
				raise GatewayError(str(e)) from None
			if not out.get("authorization_url"):
				raise GatewayError("estavo-hooks returned no checkout link")
			return {
				"checkout_url": out["authorization_url"], "account_number": None, "account_name": None, "bank": "Paystack checkout",
				"split_note": out.get("split_note"), "expected_amount": f"{Decimal(amount_kobo) / 100:.2f}", "expires_at": ours.isoformat(),
			}
		# Pay with Transfer: a one-time account for this payment, shown on our own page (spec 6, phase 3c)
		import datetime as dt

		from estate_ops.payments.sessions import _parse_expiry

		asked = (dt.datetime.now(dt.UTC) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")
		try:
			out = hooks_client.call("POST", "/v1/transfer", dict(body, expires_at=asked))
		except hooks_client.HooksError as e:
			raise GatewayError(str(e)) from None
		if not out.get("account_number"):
			raise GatewayError("estavo-hooks returned no transfer account")
		given = _parse_expiry(out.get("expires_at"), None) if out.get("expires_at") else None
		expires = given if given and given < ours else ours  # the account dies when Paystack says; never show a longer time than ours
		return {
			"checkout_url": None, "account_number": out["account_number"], "account_name": out.get("account_name"),
			"bank": out.get("bank") or "Paystack", "split_note": out.get("split_note"),
			"expected_amount": f"{Decimal(amount_kobo) / 100:.2f}", "expires_at": expires.isoformat(),
		}

	def verify_transaction(self, reference: str) -> dict:
		"""GET /transaction/verify/:reference: Paystack's `data` object (status, amount in kobo, currency, reference, id, gateway_response, ...)."""
		if self.mock:
			if "/transaction/verify/:reference" in MOCK_ERRORS:
				raise GatewayError(f"key lacks permission for /transaction/verify/:reference (HTTP {MOCK_ERRORS['/transaction/verify/:reference']})")
			if reference not in MOCK_VERIFY:
				raise GatewayError("Mock mode: no verify answer was set up for this reference.")
			return dict(MOCK_VERIFY[reference])
		from estate_ops.payments import hooks_client

		try:
			out = hooks_client.call("GET", "/v1/verify/" + requests.utils.quote(reference, safe=""))
		except hooks_client.HooksError as e:
			raise GatewayError(str(e)) from None
		data = out.get("data") if isinstance(out.get("data"), dict) else {}
		record_share(reference, out.get("share"))
		return data

	def parse_webhook(self, payload: dict) -> dict:
		"""The event as the shared processing code reads it. The amount here is the WEBHOOK's own claim; the money is only ever
		posted from the verify call's answer."""
		data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
		return {
			"reference": str(data.get("reference") or ""), "gateway_ref": str(data["id"]) if data.get("id") not in (None, "") else None,
			"status": str(data.get("status") or "UNKNOWN").upper(), "amount": _naira(data.get("amount")), "event": str(payload.get("event") or ""),
			**_payer(data),
		}

	def norm_from_verify(self, data: dict, reference: str) -> dict:
		"""Shared-processing `norm` from the verify answer: SUCCESS only when Paystack confirms success, in NGN, for OUR reference."""
		problems = []
		if str(data.get("status") or "").lower() != "success":
			problems.append(f"status {data.get('status')!r}")
		if str(data.get("currency") or "").upper() != "NGN":
			problems.append(f"currency {data.get('currency')!r}")
		if str(data.get("reference") or "") != reference:
			problems.append("reference differs")
		return {
			"reference": reference, "gateway_ref": str(data["id"]) if data.get("id") not in (None, "") else None,
			"status": "SUCCESS" if not problems else "NOT_CONFIRMED: " + ", ".join(problems), "amount": _naira(data.get("amount")), **_payer(data),
		}

	def query_reference(self, reference: str) -> list:
		data = self.verify_transaction(reference)
		if not data:
			return []
		norm = self.norm_from_verify(data, reference)
		raw = str(data.get("status") or "").upper()
		status = "SUCCESS" if norm["status"] == "SUCCESS" else ("UNCONFIRMED" if raw == "SUCCESS" else raw)  # "success" in the wrong currency or for another reference is not a success
		return [{"status": status, "gateway_ref": norm["gateway_ref"], "reference": str(data.get("reference") or "") or None,
			"amount": norm["amount"], "sender_name": norm.get("sender_name"), "paid_at": norm.get("paid_at")}]

	def test_connection(self) -> str:
		"""estavo-hooks' view of this estate: key mode, licence, subaccount (the key itself is never on the site)."""
		if self.mock:
			return "Mock mode is on: no call was made to Paystack."
		from estate_ops.payments import hooks_client

		try:
			st = hooks_client.call("GET", "/v1/status")
		except hooks_client.HooksError as e:
			raise GatewayError(str(e)) from None
		tenant_env = st.get("environment")
		mine = "live" if self.environment == "live" else "test"
		if tenant_env and tenant_env != mine:
			return (f"Environment mismatch: this estate is on Paystack {tenant_env}, but this gateway account is {self.environment}. "
			        "Payments are refused until they match (ESTAVO Master switches either one).")
		if st.get("key") not in ("test", "live"):
			return f"estavo-hooks has no usable Paystack {tenant_env or mine} key ({st.get('key')}); ESTAVO Master installs it."
		if not st.get("subaccount") and st.get("no_subaccount_test"):
			return (f"OK: estavo-hooks on {st.get('key')} keys; licence {st.get('licence')}; no subaccount yet, so test payments go to "
			        "the main account without a split while Paystack's checks are pending (staging only).")
		if not st.get("subaccount"):
			return "estavo-hooks answers, but this estate has no Paystack subaccount yet (ESTAVO Master creates it)."
		if not st.get("subaccount_verified") and st.get("key") == "live":
			return "Subaccount awaiting verification: live payments stay off until Paystack verifies it."
		return f"OK: estavo-hooks on {st.get('key')} keys; licence {st.get('licence')}; subaccount {'verified' if st.get('subaccount_verified') else 'not yet verified'}."

	def refund(self, reference: str, amount_kobo: int | None = None, note: str = "") -> dict:
		from estate_ops.payments import hooks_client

		try:
			return hooks_client.call("POST", "/v1/refund", {"reference": reference, "amount_kobo": amount_kobo, "note": note, "by": frappe.session.user})
		except hooks_client.HooksError as e:
			raise GatewayError(str(e)) from None


def record_share(reference: str, share: dict | None):
	"""Both shares, as estavo-hooks recorded them from Paystack's fees_split, on the session (kobo -> naira)."""
	if not share or not reference:
		return
	name = frappe.db.get_value("Gateway Transaction", {"our_ref": reference}, "name")
	if name:
		frappe.db.set_value("Gateway Transaction", name, {
			"paystack_fee": _naira(share.get("paystack_fee")) or 0, "flexsource_fee": _naira(share.get("flexsource_share")) or 0,
			"estate_share": _naira(share.get("estate_share")) or 0}, update_modified=False)
def _naira(kobo):
	"""Paystack amounts are kobo integers; the shared code works in naira Decimals."""
	try:
		return Decimal(str(kobo)) / 100 if kobo not in (None, "") else None
	except InvalidOperation:
		return None


def _local_time(value):
	"""Paystack's ISO time (UTC, "Z") as a naive datetime in the system time zone; None if it cannot be read."""
	if not value:
		return None
	try:
		from dateutil import parser as dateparser
		from dateutil import tz
		from frappe.utils import get_system_timezone

		parsed = dateparser.parse(str(value))
		if parsed.tzinfo is not None:
			parsed = parsed.astimezone(tz.gettz(get_system_timezone())).replace(tzinfo=None)
		return parsed
	except Exception:
		return None


def _payer(data: dict) -> dict:
	auth = data.get("authorization") if isinstance(data.get("authorization"), dict) else {}

	return {
		"sender_name": str(auth.get("sender_name") or auth.get("account_name") or "") or None, "sender_bank": str(auth.get("sender_bank") or auth.get("bank") or "") or None,
		"paid_at": _local_time(data.get("paid_at") or data.get("paidAt") or data.get("transaction_date")),
	}


# -- the endpoint ----------------------------------------------------------------

def paystack_accounts(only_enabled: bool = True) -> list:
	filters = {"provider": "Paystack"}
	if only_enabled:
		filters["enabled"] = 1
	return [frappe.get_doc("Estate Payment Gateway", n) for n in frappe.get_all("Estate Payment Gateway", filters=filters, pluck="name", order_by="creation")]


def _accept(account, payload: dict, text: str, event_type: str, reference: str, scheme: str, seen: str, client_ip: str | None) -> tuple:
	"""Verified: store the raw event, answer 200, queue the work. A refund.* event is only stored."""
	from estate_ops.payments import processing
	from estate_ops.payments.service_user import as_gateway

	norm = PaystackAdapter(account).parse_webhook(payload)
	known = bool(frappe.db.exists("Gateway Transaction", {"our_ref": reference, "gateway_account": account.name}))
	with as_gateway():
		event = processing.record_event(account.name, norm, text, "webhook", client_ip=client_ip, event_type=event_type)
		note = f"headers received: {seen}; verified by {scheme}"
		if scheme != "estavo-hooks" and client_ip and client_ip not in PAYSTACK_IPS:
			note += f"; source address {client_ip} is not on Paystack's list"
		if event_type.startswith("refund."):
			result = "stored, no action taken (refund events are not acted on yet)"
		elif event_type not in PROCESSED_EVENTS:
			result = "stored, event type not acted on"
		elif not known:
			result = "unknown reference"
		else:
			result = "queued"
		frappe.db.set_value("Gateway Event", event, {"process_result": result[:140], "signature_header": scheme, "signature_note": note[:500], "processed": 0})
		frappe.db.commit()
	if result == "queued":
		_enqueue(account.name, reference, event_type, event)
	return 200, result


def _enqueue(account: str, reference: str, event_type: str, event: str) -> None:
	"""Background processing, deduplicated on (gateway account, reference, event type). Under tests it runs at once."""
	if frappe.flags.in_test:
		process_stored_event(event)
		return
	frappe.enqueue(
		"estate_ops.payments.paystack.process_stored_event", queue="short", event_name=event, enqueue_after_commit=True,
		job_id=f"paystack:{account}:{reference}:{event_type}", deduplicate=True,
	)


# -- processing (background) -----------------------------------------------------

def process_stored_event(event_name: str):
	"""Work on one stored, verified event. Safe to run twice (the shared code locks the session and posts once)."""
	from estate_ops.payments import processing
	from estate_ops.payments.service_user import as_gateway

	event = frappe.get_doc("Gateway Event", event_name)
	account = frappe.get_doc("Estate Payment Gateway", event.gateway_account)
	adapter = PaystackAdapter(account)
	payload = json.loads(event.raw_payload)
	kind, reference = str(payload.get("event") or ""), str((payload.get("data") or {}).get("reference") or "")
	with as_gateway():
		if kind == SUCCESS_EVENT:
			return _on_success(account, adapter, event_name, reference)
		if kind == FAILED_EVENT:
			return _on_failed(account, adapter, event_name, reference, payload)
		if kind == REJECTED_EVENT:
			return _mark_rejected(account, event_name, reference, str((payload.get("data") or {}).get("gateway_response") or payload["data"].get("message") or "rejected by the bank"))
	return None


def _result(event_name: str, text: str) -> None:
	frappe.db.set_value("Gateway Event", event_name, "process_result", text[:140])
	frappe.db.commit()


def _on_success(account, adapter, event_name: str, reference: str):
	from estate_ops.payments import processing

	try:
		verified = adapter.verify_transaction(reference)
	except GatewayError as e:
		_result(event_name, f"verify call failed, left for the missed-payment check: {e}")  # nothing posted from the webhook's own claim
		return None
	norm = adapter.norm_from_verify(verified, reference)
	return processing.process_event(account, norm, event_name)


def _on_failed(account, adapter, event_name: str, reference: str, payload: dict):
	"""charge.failed: like bank.transfer.rejected, but only if /transaction/verify confirms the transaction failed."""
	try:
		verified = adapter.verify_transaction(reference)
	except GatewayError as e:
		_result(event_name, f"charge.failed not confirmed (verify call failed), nothing changed: {e}")
		return None
	if str(verified.get("status") or "").lower() != "failed":
		_result(event_name, f"charge.failed not confirmed by verify (status {verified.get('status')!r}), nothing changed")
		return None
	reason = str(verified.get("gateway_response") or (payload.get("data") or {}).get("gateway_response") or "failed")
	return _mark_rejected(account, event_name, reference, reason, amount=_naira(verified.get("amount")))


def _mark_rejected(account, event_name: str, reference: str, reason: str, amount=None):
	from estate_ops.payments import processing

	name = frappe.db.get_value("Gateway Transaction", {"our_ref": reference, "gateway_account": account.name}, "name")
	if not name:
		_result(event_name, "unknown reference")
		return 200, "unknown reference"
	status = frappe.db.sql("select status from `tabGateway Transaction` where name = %s for update", name)[0][0]
	if status not in processing.OPEN:
		_result(event_name, f"ignored: session is {status}")
		return 200, "already resolved"
	extra = {"mismatch_amount": float(amount)} if amount else {}
	processing.set_status(name, "MISMATCH", f"rejected: {reason}"[:140], gateway_reason=reason[:300], **extra)
	_result(event_name, f"MISMATCH (rejected): {reason}")
	return 200, "rejected recorded"
