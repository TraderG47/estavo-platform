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
    cutoff      E-7 .. E         (notices at 7 and 1 days; nothing changes for anyone)
    grace       E+1 .. E+7G      (warnings only)
    hold        from E+7G+1      (staff tools and new access codes paused until a new licence; residents are not affected)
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
METHODS = ("company",)  # "resident" arrives with phase 3a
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
# Licences issued from 21 Dec carry the plan (licence wallet spec section 0) and its terms; older ones have neither and keep working.
OPTIONAL_KEYS = {"plan", "terms"}
PLANS = ("flow", "annual", "perpetual")  # ESTAVO Flow, ESTAVO Annual, ESTAVO Own
PLAN_MODE = {"flow": "perpetual", "annual": "term", "perpetual": "perpetual"}  # the schedule each plan runs on

# The terms of a licence (all signed, Master-only). name: (kind, minimum, maximum, default); a default of None means the Master
# must give it. Money is naira. The prices are PLACEHOLDERS until Gabriel sets real ones (Q47); the figures that were decided
# on 23 Dec (Q52, Q47-Q50) are real defaults.
_NUM, _INT, _STR, _DATE = "number", "int", "str", "date"
SHARED_TERMS = {
	"licensed_units": (_INT, 1, 100000, None),          # a minimum commitment, never a ceiling (spec 2a)
	"overage_unit_price": (_NUM, 0, 10_000_000, 1000),   # units above the licensed count: the Flow unit price unless set (PLACEHOLDER)
	"whatsapp_margin_percent": (_NUM, 0, 500, 20),       # PLACEHOLDER
	"vat_percent": (_NUM, 0, 100, 7.5),
	"wallet_grace_days": (_INT, 1, 60, 7),               # grace when the credit is empty (Q48)
	"topup_fee_bearer": (_STR, ("client", "flexsource"), None, "client"),  # who bears Paystack's fee on an online top-up (Gabriel, 23 Dec)
}
PLAN_TERMS = {
	"flow": {
		"billing_basis": (_STR, ("per_unit", "percent_of_rent", "flat"), None, "per_unit"),
		"unit_price": (_NUM, 0, 10_000_000, 1000),          # per billable unit per month (PLACEHOLDER)
		"billable_unit_rule": (_STR, ("occupied_with_floor", "all_declared"), None, "occupied_with_floor"),  # Q49
		"minimum_monthly_charge": (_NUM, 0, 100_000_000, 0),
		"rent_fee_percent": (_NUM, 0, 100, 0),
		"rent_fee_minimum_per_unit": (_NUM, 0, 10_000_000, 0),
		"flat_monthly_charge": (_NUM, 0, 1_000_000_000, 0),
		"onboarding_fee": (_NUM, 0, 1_000_000_000, 0),
		"prepay_months_at_onboarding": (_INT, 0, 12, 2),    # Q48
		"sweep_cap_percent": (_NUM, 0, 10, 3),
		"wallet_target_months": (_INT, 1, 3, 1),
		"wallet_buffer": (_NUM, 0, 1_000_000_000, 0),
		"annual_prepay_discount_percent": (_NUM, 0, 50, 10),
		"whatsapp_allowance_per_month": (_INT, 0, 1_000_000, 0),
	},
	"annual": {
		"term_months": (_INT, (12, 24), None, 12),
		"annual_price": (_NUM, 0, 10_000_000_000, 0),       # the undiscounted price of a year (PLACEHOLDER: the Master sets it)
		"prepay_discount_percent": (_NUM, 0, 50, 10),       # 10% for 12 months, 15% for 24 (Q52)
		"renewal_invoice_days": (_INT, 1, 120, 30),         # Q52
		"whatsapp_allowance_per_month": (_INT, 0, 1_000_000, 500),  # Q52, then metered
	},
	"perpetual": {
		"licence_fee": (_NUM, 0, 10_000_000_000, 500_000),         # one-off (Q52)
		"annual_maintenance": (_NUM, 0, 10_000_000_000, 250_000),  # a year (Q52)
		"maintenance_paid_until": (_DATE, None, None, None),       # the day maintenance runs to: after it, grace then hold
		"whatsapp_allowance_per_month": (_INT, 0, 1_000_000, 0),
	},
}

# The platform texts (spec 9.2). Not settings: no tenant can change, translate or brand them.
HOLD_TEXT_DESK = "ESTAVO licence expired. Contact Flexsource for ESTAVO renewal."
HOLD_TEXT_RESIDENT = "This service is temporarily unavailable. Please contact your estate management."
CREDIT_HOLD_TEXT = ("ESTAVO prepaid subscription credit is empty, so staff tools are paused. Residents can still pay their dues. "
                    "Top up the credit to restore them, or contact Flexsource.")
CREDIT_AWAITING_TEXT = "ESTAVO is waiting for the onboarding prepayment to arrive. Staff tools open as soon as it is received."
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


def terms_spec(plan: str) -> dict:
	if plan not in PLANS:
		raise LicenceInvalid(f"plan must be one of {PLANS}")
	return {**SHARED_TERMS, **PLAN_TERMS[plan]}


def default_terms(plan: str, start: dt.date | None = None) -> dict:
	"""Every term that has a default, for the plan (what `ops/license.py issue` starts from before the Master's own values)."""
	out = {name: spec[3] for name, spec in terms_spec(plan).items() if spec[3] is not None}
	if plan == "perpetual" and start:
		out["maintenance_paid_until"] = add_years(start, 1).isoformat()  # the first year's maintenance is part of the one-off fee
	return out


def _check_term(name: str, spec: tuple, value):
	kind, lo, hi, _default = spec
	if kind == _STR:
		if value not in lo:
			raise LicenceInvalid(f"{name} must be one of {lo}")
		return
	if kind == _DATE:
		_date(value, name)
		return
	if isinstance(value, bool) or not isinstance(value, (int, float)):
		raise LicenceInvalid(f"{name} must be a number")
	if kind == _INT and (isinstance(value, float) and not value.is_integer()):
		raise LicenceInvalid(f"{name} must be a whole number")
	if isinstance(lo, tuple):
		if value not in lo:
			raise LicenceInvalid(f"{name} must be one of {lo}")
	elif not (lo <= value <= hi):
		raise LicenceInvalid(f"{name} must be between {lo} and {hi}")


def validate_terms(plan: str, terms: dict) -> None:
	spec = terms_spec(plan)
	if not isinstance(terms, dict):
		raise LicenceInvalid("terms must be a set of named values")
	extra = sorted(set(terms) - set(spec))
	if extra:
		raise LicenceInvalid(f"terms the {plan} plan does not have: {extra}")
	for name, s in spec.items():
		if name not in terms:
			if s[3] is None and not (plan == "perpetual" and name == "maintenance_paid_until"):
				raise LicenceInvalid(f"the {plan} plan needs {name}")
			continue
		_check_term(name, s, terms[name])
	if plan == "flow":
		basis = terms.get("billing_basis", "per_unit")
		if basis == "per_unit" and not terms.get("unit_price", 0) > 0:
			raise LicenceInvalid("a per-unit Flow licence needs a unit_price above 0")
		if basis == "percent_of_rent" and not terms.get("rent_fee_percent", 0) > 0:
			raise LicenceInvalid("a percent-of-rent Flow licence needs a rent_fee_percent above 0")
		if basis == "flat":
			if not terms.get("flat_monthly_charge", 0) > 0:
				raise LicenceInvalid("a flat Flow licence needs a flat_monthly_charge above 0")
			if terms.get("sweep_cap_percent", 0):
				raise LicenceInvalid("a flat Flow licence has no sweep (sweep_cap_percent must be 0)")


def plan_of(payload: dict) -> str | None:
	"""The plan of a licence; None for one issued before plans existed (and for a demo)."""
	return payload.get("plan")


def validate_payload(p: dict) -> None:
	keys = set(p)
	if not (PAYLOAD_KEYS <= keys <= PAYLOAD_KEYS | OPTIONAL_KEYS):
		raise LicenceInvalid(f"payload keys differ: missing {sorted(PAYLOAD_KEYS - keys)}, extra {sorted(keys - PAYLOAD_KEYS - OPTIONAL_KEYS)}")
	if ("plan" in p) != ("terms" in p):
		raise LicenceInvalid("plan and terms go together")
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
	start = _date(p["start"], "start")
	if "plan" in p:
		validate_terms(p["plan"], p["terms"])
		if p["mode"] != PLAN_MODE[p["plan"]]:
			raise LicenceInvalid(f"the {p['plan']} plan runs on mode {PLAN_MODE[p['plan']]}, not {p['mode']}")
		if p["plan"] == "annual" and p["expiry"] != add_months(start, p["terms"]["term_months"]).isoformat():
			raise LicenceInvalid("an Annual licence ends exactly term_months after it starts")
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
	plan: str | None = None     # flow | annual | perpetual; None for a licence from before plans
	credit: str | None = None   # the prepaid subscription credit: None | grace | hold | awaiting_prepayment (staff tools only, never residents)
	credit_since: dt.date | None = None  # the day the credit went below zero
	credit_until: dt.date | None = None  # the last day of the credit's grace
	start: dt.date | None = None
	expiry: dt.date | None = None
	grace_weeks: int | None = None
	cutoff_on: dt.date | None = None    # 7 days before expiry: the notice stage (payments are not closed)
	grace_until: dt.date | None = None  # last day of grace
	hold_from: dt.date | None = None
	days_left: int | None = None        # to expiry (negative after it)

	@property
	def payments_open(self) -> bool:
		"""Always True (Gabriel, 26 Dec): a lapsed licence never closes residents' online payment, in the cut-off, grace or hold.
		Kept as a property because the site, estavo-hooks and the console all read it."""
		return True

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
	              grace_weeks=payload["grace_weeks"], plan=plan_of(payload))
	due = payload["expiry"]
	if payload["mode"] == "perpetual":
		# Own (perpetual): unpaid annual maintenance runs on the same schedule as an expiry (notices, grace, then hold)
		due = (payload.get("terms") or {}).get("maintenance_paid_until") if plan_of(payload) == "perpetual" else None
		if not due:
			return State(status="active", **common)
	expiry = dt.date.fromisoformat(due)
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


def apply_credit(state: State, payload: dict | None, snapshot: dict | None, today: dt.date) -> State:
	"""The prepaid subscription credit's effect on the licence state (licence wallet spec 4.5, 8): a Flow licence is not active until its
	onboarding prepayment has arrived; a credit below zero (any plan) starts grace for `wallet_grace_days`, then hold. Hold pauses staff
	tools only: `status` is untouched, so residents keep paying. A credit back at zero or above ends it. `snapshot` is what estavo-hooks last
	said (activated, balance, negative_since); without one nothing changes: a hooks that is down never holds a client."""
	if not state.valid or not payload or not payload.get("terms") or not snapshot:
		return state
	if payload.get("plan") == "flow" and snapshot.get("activated") is False:
		return dataclasses.replace(state, credit="awaiting_prepayment")
	since = snapshot.get("negative_since")
	if not since or float(snapshot.get("balance") or 0) >= 0:
		return state
	since = dt.date.fromisoformat(since)
	until = since + dt.timedelta(days=int(payload["terms"].get("wallet_grace_days", 7)))
	return dataclasses.replace(state, credit="grace" if today <= until else "hold", credit_since=since, credit_until=until)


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
