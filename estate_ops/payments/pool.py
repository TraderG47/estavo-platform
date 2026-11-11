"""The Squad transfer-account pool (ported from v1's `main.php create-pool / pool-status`).

Every payment in progress holds one pool account for its transfer window, so the pool size limits how many
residents can pay at the same moment. A gateway's **Target pool size** says how many to keep ready; this
module provisions accounts up to it. Squad has no documented endpoint that lists or counts pool accounts,
so we keep our own running count (and say plainly when Squad's number is unknown).

When the pool is exhausted the resident is told "Payments are busy", the attempt is recorded as a FAILED
Gateway Transaction, and the System Managers are told (a staff alert, even with notifications off, at most
one an hour) to top the pool up."""

import time

import frappe
from frappe.utils import add_to_date, now_datetime

from estate_ops.payments import gateway
from estate_ops.payments.providers import GatewayError, get_adapter

PAUSE_SECONDS = 0.25  # between provisioning calls, to be polite to the API (v1: 250 ms)
ALERT_WHAT = "Pool exhausted alert"
BUSY_MESSAGE = "Payments are busy, please try again in a few minutes."
# What Squad's refusal looks like when no pool account is free. Squad does not document the wording, so these are matched
# loosely (case-insensitively) and extended once the real message has been seen.
EXHAUSTED_HINTS = ("no available", "not available", "none available", "no free", "no virtual account", "pool", "exhaust", "no account")
_LOG = "estate_pool"


def is_exhausted(message: str) -> bool:
	text = (message or "").lower()
	return "not profiled" not in text and any(hint in text for hint in EXHAUSTED_HINTS)


def needed_to_reach_target(account) -> int:
	return max(int(account.target_pool_size or 0) - int(account.pool_accounts_created or 0), 0)


def provision(gateway_name: str, count: int | None = None, say=None) -> dict:
	"""Provision `count` pool accounts (or enough to reach the gateway's Target pool size when `count` is
	None), 250 ms apart, reporting each result through `say` and the log (never a key). Records the running
	count and the time on the gateway. Returns {requested, created, failed}."""
	say = say or (lambda *_: None)  # a background job has no screen; the log still records every call
	account = frappe.get_doc("Estate Payment Gateway", gateway_name)
	wanted = needed_to_reach_target(account) if count is None else int(count)
	adapter = get_adapter(account)
	logger = frappe.logger(_LOG)
	created = failed = 0
	say(f"Gateway {account.name} ({account.environment}{', mock mode: no calls are made to Squad' if account.mock_mode else ''}): "
		f"target {int(account.target_pool_size or 0)}, recorded as created {int(account.pool_accounts_created or 0)}; provisioning {wanted}.")
	for i in range(1, wanted + 1):
		try:
			result = adapter.create_pool_account()
			ok, detail = bool(result.get("ok")), f"status={result.get('status')} message={result.get('message')}"
		except GatewayError as e:
			ok, detail = False, str(e)
		created, failed = created + ok, failed + (not ok)
		line = f"[{i}/{wanted}] {'OK' if ok else 'FAIL'}: {detail}"
		say("  " + line)
		logger.info(f"{account.name} {line}")
		if i < wanted:
			time.sleep(PAUSE_SECONDS)
	if wanted:
		account.db_set({"pool_accounts_created": int(account.pool_accounts_created or 0) + created, "last_pool_top_up": now_datetime()})
		gateway.log_change("Pool top-up", None, f"{created} created, {failed} failed (target {int(account.target_pool_size or 0)})", account.name, None, notify=False)
		frappe.db.commit()
	say(f"Summary: created {created}, failed {failed}.")
	return {"requested": wanted, "created": created, "failed": failed}


def status(gateway_name: str) -> dict:
	"""{known, squad_count, recorded, target, last_top_up, text}: honest about what is and is not known."""
	account = frappe.get_doc("Estate Payment Gateway", gateway_name)
	squad_count = get_adapter(account).query_pool_count()
	recorded, target = int(account.pool_accounts_created or 0), int(account.target_pool_size or 0)
	if squad_count is None:
		text = ("Existing pool count (from Squad): UNKNOWN. Squad documents no endpoint that lists or counts pool accounts, "
			"so the only reliable figure is our own record of what was provisioned through this system.")
	else:
		text = f"Existing pool count (from Squad): {squad_count}."
	return {"known": squad_count is not None, "squad_count": squad_count, "recorded": recorded, "target": target, "last_top_up": account.last_pool_top_up, "text": text}


def alert_exhausted(account, reference: str) -> bool:
	"""Tell the System Managers the pool ran out and suggest a top-up: a staff alert (sent even with notifications
	off), at most one an hour. Returns True if an alert was sent."""
	since = add_to_date(now_datetime(), hours=-1)
	if frappe.db.exists("Gateway Change Log", {"what": ALERT_WHAT, "gateway_account": account.name, "creation": [">", since]}):
		return False
	gateway.log_change(ALERT_WHAT, None, f"pool exhausted at {reference}", account.name, None, notify=False)
	gateway.email_system_managers(
		None, f"Squad transfer accounts ran out ({account.account_name})",
		f"<p>A resident could not pay because no transfer account was free on <b>{frappe.utils.escape_html(account.account_name)}</b> "
		f"(target pool size {int(account.target_pool_size or 0)}, {int(account.pool_accounts_created or 0)} recorded as created). They were told payments are busy.</p>"
		"<p>Top the pool up: Desk &gt; Estate Payment Gateway &gt; this gateway &gt; <b>Top up pool to target</b> (raise the Target pool size first if it is too low), "
		f"or run <code>bench --site &lt;site&gt; squad-create-pool {frappe.utils.escape_html(account.name)} [N]</code>. At most one alert is sent an hour.</p>",
	)
	return True


def record_failed(account, session_fields: dict, reference: str, reason: str) -> None:
	"""Keep a record of a transfer account we could not obtain (status FAILED, with the reason)."""
	frappe.get_doc(
		{"doctype": "Gateway Transaction", "our_ref": reference, "status": "FAILED", "gateway_account": account.name, "environment": account.environment,
		 "last_error": reason[:400], "resolved_on": now_datetime(), **session_fields}
	).insert(ignore_permissions=True)
	frappe.db.commit()  # the caller is about to raise: keep the record
