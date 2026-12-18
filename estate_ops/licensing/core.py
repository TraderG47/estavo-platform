"""ESTAVO licences: the signed document, its verification and the schedule (spec section 9).

Pure Python (only `cryptography`), no Frappe: the same code signs on the ops host (ops/license.py) and verifies
on every site, and its tests run without a bench.

A licence document, stored in the site's site_config.json as `estavo_licence`:

    {"payload": {...}, "sig": "<base64 Ed25519 signature of canonical(payload)>"}

The payload names its signing key (`kid`), the tenant, site and short code it belongs to, the method, mode, dates
and grace. Dates are the estate's calendar dates (ISO `YYYY-MM-DD`); a licence is valid up to and including its
expiry date.

Schedule (E = expiry, G = grace weeks):
    active      more than 30 days before E
    warning     E-30 .. E-8      (notices at 30 and 14 days)
    cutoff      E-7 .. E         (no new payment sessions; notices at 7 and 1 days)
    grace       E+1 .. E+7G      (warnings only; online payment still closed)
    hold        from E+7G+1      (service on hold until a new licence)
A missing, forged, edited or foreign licence starts grace on the day it was first seen (G = the last valid
licence's grace, or 1 week), then hold.
"""

from __future__ import annotations

import base64
import dataclasses
import datetime as dt
import json

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

VERSION = 1
METHODS = ("company", "resident")  # resident-paid: the Technology Service Fee (9.3)
FEE_BASES = ("percent", "fixed")
FEE_KEYS = {"basis", "value", "unpaid_days"}
FEE_MAX_PERCENT = 20
UNPAID_DAYS = 14
MODES = ("demo", "term", "perpetual")
DEMO_MONTHS = (1, 2, 3)
TERM_YEARS = (1, 2, 3, 4, 5)
GRACE_WEEKS = (1, 2, 3, 4)
WARNING_DAYS = (30, 14, 7, 1)
CUTOFF_DAYS = 7
FALLBACK_GRACE_WEEKS = 1

PAYLOAD_KEYS = {
	"v", "kid", "serial", "tenant", "site", "short_code", "method", "mode", "start", "expiry", "grace_weeks",
	"issued_at", "issuer",
}

# The platform texts (spec 9.2). Not settings: no tenant can change, translate or brand them.
HOLD_TEXT_DESK = "ESTAVO licence expired. Contact Flexsource for ESTAVO renewal."
HOLD_TEXT_RESIDENT = "This service is temporarily unavailable. Please contact your estate management."
MANUAL_GATE_TEXT = (
	"Manual verification: access codes cannot be checked right now. Confirm each visitor with the resident "
	"before letting them in, and record every entry."
)
PAYMENTS_CLOSED_TEXT = "Online payment is unavailable at the moment. Please contact your estate management."


class LicenceInvalid(Exception):
	"""The document is missing, malformed, not signed by a known key, or not for this site."""


# --- signing -------------------------------------------------------------------------------------------------

def canonical(payload: dict) -> bytes:
	return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def public_key_b64(private_key: Ed25519PrivateKey) -> str:
	from cryptography.hazmat.primitives import serialization

	raw = private_key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
	return base64.b64encode(raw).decode()


def sign(payload: dict, private_key: Ed25519PrivateKey) -> dict:
	validate_payload(payload)
	return {"payload": payload, "sig": base64.b64encode(private_key.sign(canonical(payload))).decode()}


def verify(doc, public_keys: dict, *, site: str) -> dict:
	"""The payload of a genuine licence for `site`, or LicenceInvalid. `public_keys`: {kid: base64 raw key}."""
	if isinstance(doc, str):
		try:
			doc = json.loads(doc)
		except ValueError as e:
			raise LicenceInvalid("not valid JSON") from e
	if not isinstance(doc, dict) or set(doc) != {"payload", "sig"} or not isinstance(doc["payload"], dict):
		raise LicenceInvalid("not a licence document")
	payload = doc["payload"]
	key = public_keys.get(payload.get("kid"))
	if not key:
		raise LicenceInvalid(f"unknown signing key {payload.get('kid')!r}")
	try:
		Ed25519PublicKey.from_public_bytes(base64.b64decode(key)).verify(base64.b64decode(doc["sig"]), canonical(payload))
	except (InvalidSignature, ValueError) as e:
		raise LicenceInvalid("bad signature") from e
	validate_payload(payload)
	if payload["site"] != site:
		raise LicenceInvalid(f"licence is for {payload['site']}, not {site}")
	return payload


# --- payload rules -------------------------------------------------------------------------------------------

def _date(value, name) -> dt.date:
	try:
		return dt.date.fromisoformat(value)
	except (TypeError, ValueError) as e:
		raise LicenceInvalid(f"{name} must be a date (YYYY-MM-DD)") from e


def validate_payload(p: dict) -> None:
	expected = PAYLOAD_KEYS | ({"fee"} if p.get("method") == "resident" else set())
	if set(p) != expected:
		raise LicenceInvalid(f"payload keys differ: missing {sorted(expected - set(p))}, extra {sorted(set(p) - expected)}")
	if p["v"] != VERSION:
		raise LicenceInvalid(f"unsupported licence version {p['v']!r}")
	if p["method"] not in METHODS:
		raise LicenceInvalid(f"method must be one of {METHODS}")
	if p["mode"] not in MODES:
		raise LicenceInvalid(f"mode must be one of {MODES}")
	if p["grace_weeks"] not in GRACE_WEEKS or isinstance(p["grace_weeks"], bool):
		raise LicenceInvalid("grace_weeks must be a whole number of weeks from 1 to 4")
	for key in ("serial", "tenant", "site", "short_code", "kid", "issued_at", "issuer"):
		if not isinstance(p[key], str) or not p[key]:
			raise LicenceInvalid(f"{key} must be a non-empty string")
	if p["method"] == "resident":
		_validate_fee(p["fee"])
		if p["mode"] != "perpetual":
			raise LicenceInvalid("a resident-paid licence has no expiry (mode perpetual)")
	start = _date(p["start"], "start")
	if p["mode"] == "perpetual":
		if p["expiry"] is not None:
			raise LicenceInvalid("a perpetual licence has no expiry")
		return
	expiry = _date(p["expiry"], "expiry")
	if expiry < start:
		raise LicenceInvalid("expiry is before start")
	if p["mode"] == "demo" and expiry > add_months(start, max(DEMO_MONTHS)):
		raise LicenceInvalid("a demo lasts at most 3 months")
	if p["mode"] == "term" and expiry > add_years(start, max(TERM_YEARS)):
		raise LicenceInvalid("a term lasts at most 5 years")


def _validate_fee(fee) -> None:
	"""The Technology Service Fee terms (9.3): a percentage of the estate contribution, or a fixed sum per invoice in
	kobo, and the days after an invoice's due date before an unpaid fee restricts the resident."""
	if not isinstance(fee, dict) or set(fee) != FEE_KEYS:
		raise LicenceInvalid(f"fee must have exactly the keys {sorted(FEE_KEYS)}")
	if fee["basis"] not in FEE_BASES:
		raise LicenceInvalid(f"fee basis must be one of {FEE_BASES}")
	value = fee["value"]
	if isinstance(value, bool) or not isinstance(value, (int, float)):
		raise LicenceInvalid("fee value must be a number")
	if fee["basis"] == "percent" and not 0 < value <= FEE_MAX_PERCENT:
		raise LicenceInvalid(f"a percentage fee is above 0 and at most {FEE_MAX_PERCENT}")
	if fee["basis"] == "fixed" and (not isinstance(value, int) or value <= 0):
		raise LicenceInvalid("a fixed fee is a whole number of kobo above 0")
	days = fee["unpaid_days"]
	if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 90:
		raise LicenceInvalid("unpaid_days is a whole number of days from 1 to 90")


def add_months(d: dt.date, months: int) -> dt.date:
	"""The day before the same day `months` later (a 1-month demo from 18 Dec runs to 17 Jan inclusive)."""
	m = d.month - 1 + months
	y, m = d.year + m // 12, m % 12 + 1
	day = min(d.day, [31, 29 if y % 4 == 0 and (y % 100 or y % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1])
	return dt.date(y, m, day) - dt.timedelta(days=1)


def add_years(d: dt.date, years: int) -> dt.date:
	"""The day before the same date `years` later (whole years, inclusive)."""
	try:
		return d.replace(year=d.year + years) - dt.timedelta(days=1)
	except ValueError:  # 29 Feb
		return dt.date(d.year + years, 3, 1) - dt.timedelta(days=1)


# --- the schedule --------------------------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class State:
	status: str                 # active | warning | cutoff | grace | hold
	valid: bool                 # a genuine licence for this site
	reason: str = ""            # why it is invalid, when it is
	serial: str | None = None
	method: str | None = None
	mode: str | None = None
	start: dt.date | None = None
	expiry: dt.date | None = None
	grace_weeks: int | None = None
	cutoff_on: dt.date | None = None    # first day without new payment sessions
	grace_until: dt.date | None = None  # last day of grace
	hold_from: dt.date | None = None
	days_left: int | None = None        # to expiry (negative after it)
	fee: dict | None = None             # resident-paid: the Technology Service Fee terms (9.3)

	@property
	def payments_open(self) -> bool:
		return self.status in ("active", "warning")

	@property
	def on_hold(self) -> bool:
		return self.status == "hold"

	@property
	def demo(self) -> bool:
		return self.mode == "demo"

	def as_dict(self) -> dict:
		out = {k: (v.isoformat() if isinstance(v, dt.date) else v) for k, v in dataclasses.asdict(self).items()}
		out.update(payments_open=self.payments_open, on_hold=self.on_hold, demo=self.demo)
		return out


def evaluate(payload: dict | None, *, today: dt.date, invalid_reason: str = "", invalid_since: dt.date | None = None,
             fallback_grace_weeks: int = FALLBACK_GRACE_WEEKS) -> State:
	"""The licence state on `today`. `payload` is a verified payload, or None when the licence is missing or invalid
	(then `invalid_since` is the day that was first seen and grace runs from it)."""
	if payload is None:
		since = invalid_since or today
		weeks = fallback_grace_weeks if fallback_grace_weeks in GRACE_WEEKS else FALLBACK_GRACE_WEEKS
		grace_until = since + dt.timedelta(days=7 * weeks - 1)
		hold_from = grace_until + dt.timedelta(days=1)
		return State(
			status="hold" if today >= hold_from else "grace", valid=False, reason=invalid_reason or "no licence",
			grace_weeks=weeks, cutoff_on=since, grace_until=grace_until, hold_from=hold_from,
		)
	start = dt.date.fromisoformat(payload["start"])
	common = dict(valid=True, serial=payload["serial"], method=payload["method"], mode=payload["mode"], start=start,
	              grace_weeks=payload["grace_weeks"], fee=payload.get("fee"))
	if payload["mode"] == "perpetual":
		return State(status="active", **common)
	expiry = dt.date.fromisoformat(payload["expiry"])
	grace_until = expiry + dt.timedelta(days=7 * payload["grace_weeks"])
	dates = dict(expiry=expiry, cutoff_on=expiry - dt.timedelta(days=CUTOFF_DAYS), grace_until=grace_until,
	             hold_from=grace_until + dt.timedelta(days=1), days_left=(expiry - today).days)
	left = dates["days_left"]
	if today > grace_until:
		status = "hold"
	elif today > expiry:
		status = "grace"
	elif left <= CUTOFF_DAYS:
		status = "cutoff"
	elif left <= max(WARNING_DAYS):
		status = "warning"
	else:
		status = "active"
	return State(status=status, **common, **dates)


def warning_due(state: State, already_sent: set) -> int | None:
	"""The warning (30, 14, 7 or 1 days) to send now, once each per licence. When days were missed only the latest
	threshold crossed is sent; the caller records every crossed threshold as sent (`crossed`)."""
	if not state.valid or state.days_left is None or state.days_left < 0:
		return None
	crossed = [d for d in WARNING_DAYS if state.days_left <= d]
	if not crossed:
		return None
	latest = min(crossed)
	return None if latest in already_sent else latest


def crossed(state: State) -> list:
	if state.days_left is None:
		return []
	return [d for d in WARNING_DAYS if state.days_left <= d]
