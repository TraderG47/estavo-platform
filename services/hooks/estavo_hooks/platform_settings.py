"""Flexsource's own platform settings: VAT and its tax number (Gabriel, 24 Dec). They are data, not code: dated, append-only rows in
estavo-hooks' ledger, so the history is the audit trail (who, when, why, from which day).

  vat_registered    true      Flexsource charges VAT. False: no VAT line, the document is an "Invoice", nothing is payable.
  prices_include_vat false    The licence prices are quoted before VAT: the credit is debited price + VAT and the invoice shows net, VAT
                              and gross. True: VAT is extracted from the price instead.
  vat_rate          7.5       Percent.
  flexsource_tax_id (unset)   Printed on every Tax Invoice. While it is unset no Tax Invoice is issued: it is held and an alert is raised.

A change applies from a billing month, never to a month already begun (the effective day of a change to a key that already has a value must
be on or after the 1st of next month), and never to an issued invoice (each keeps what it was issued with). The tax number is the one
exception on timing: it applies from the day set, because it is only printed. Until a value is set the defaults above hold, except the
tax number."""

import datetime as dt
import json
import re
from decimal import ROUND_HALF_UP, Decimal

KEYS = {
	"vat_registered": ("bool", True), "prices_include_vat": ("bool", False), "vat_rate": ("number", 7.5), "flexsource_tax_id": ("str", ""),
	# Where a client pays Flexsource by bank transfer (shown on its /subscription-credit page). Entered by Flexsource with `platform-setting`, never in
	# code, fixtures or documents. Unset: the page says to contact Flexsource.
	"bank_name": ("str", ""), "bank_account_name": ("str", ""), "bank_account_number": ("str", ""),
	# Meta's price per message in US DOLLARS, by pricing category (Meta prices Nigeria in dollars), each with its own effective date, and ONE dated
	# exchange rate `usd_ngn_rate` (naira per dollar: the rate the bank actually charged on Meta's last payment, set monthly by Flexsource; Gabriel, 26 Dec).
	# Unset means "no rate yet": a month with billable messages in a category with no USD rate, or on a day with no exchange rate, is not charged until it
	# is set (and an alert says so). Only the Master edits them (`ops/tenant.py platform-setting`), and one may take effect from the 1st of the current
	# month at the earliest.
	"wa_rate_utility": ("money", None), "wa_rate_authentication": ("money", None), "wa_rate_marketing": ("money", None), "wa_rate_service": ("money", None),
	"usd_ngn_rate": ("money", None),
}
RATE_KEYS = tuple(k for k in KEYS if k.startswith("wa_rate_")) + ("usd_ngn_rate",)
PRINTED_KEYS = ("flexsource_tax_id", "bank_name", "bank_account_name", "bank_account_number")  # only shown, so they apply from the day set
# The money terms of a licence: what is quoted to the client (before VAT unless prices_include_vat).
MONEY_TERMS = ("overage_unit_price", "unit_price", "minimum_monthly_charge", "rent_fee_minimum_per_unit", "flat_monthly_charge", "onboarding_fee")


class SettingError(ValueError):
	pass


class Vat:
	def __init__(self, registered: bool, inclusive: bool, rate: float, tax_id: str = ""):
		self.registered, self.inclusive, self.rate, self.tax_id = registered, inclusive, float(rate), tax_id

	@property
	def exclusive(self) -> bool:
		"""VAT is added on top of the price and debited with it."""
		return self.registered and not self.inclusive and self.rate > 0

	def as_dict(self) -> dict:
		return {"registered": self.registered, "inclusive": self.inclusive, "rate": self.rate}


def _parse(key: str, value):
	kind = KEYS[key][0]
	if kind == "bool":
		if str(value).strip().lower() in ("true", "yes", "1", "on"):
			return True
		if str(value).strip().lower() in ("false", "no", "0", "off"):
			return False
		raise SettingError(f"{key} is true or false")
	if kind == "money":
		try:
			amount = Decimal(str(value).strip())
		except Exception:
			raise SettingError(f"{key} is a number, for example 0.0200 (US dollars per message) or 1650 (naira per dollar)") from None
		if key == "usd_ngn_rate":
			if not amount.is_finite() or not 0 < amount <= 100000:
				raise SettingError("usd_ngn_rate is the naira the bank charged for one US dollar, above 0 (for example 1650)")
		elif not amount.is_finite() or not 0 <= amount <= 1000:
			raise SettingError(f"{key} is a price in US dollars per message between 0 and 1000, for example 0.0200")
		return format(amount.quantize(Decimal("0.0001")).normalize(), "f")
	if kind == "number":
		try:
			number = float(value)
		except (TypeError, ValueError):
			raise SettingError(f"{key} is a number") from None
		if not 0 <= number <= 100:
			raise SettingError(f"{key} is a percent between 0 and 100")
		return number
	text = " ".join(str(value).split())
	if key == "bank_account_number":
		if not re.fullmatch(r"\d{10}", text):
			raise SettingError("bank_account_number is the 10-digit account number")
	elif key in ("bank_name", "bank_account_name"):
		if not 2 <= len(text) <= 80:
			raise SettingError(f"{key} is 2 to 80 characters")
	elif not 5 <= len(text) <= 40:
		raise SettingError(f"{key} is the tax number as registered (5 to 40 characters)")
	return text


def _get(ledger, key: str, day: str):
	raw = ledger.platform_setting_at(key, day)
	return KEYS[key][1] if raw is None else json.loads(raw)


def bank_details(ledger, day) -> dict | None:
	"""Where to pay Flexsource by bank transfer, as in force on `day`; None until all three are set."""
	got = {k: _get(ledger, k, str(day)) for k in ("bank_name", "bank_account_name", "bank_account_number")}
	return None if not all(got.values()) else {"bank": got["bank_name"], "account_name": got["bank_account_name"], "account_number": got["bank_account_number"]}


def vat_for(ledger, day: dt.date | str, issued_on: dt.date | str | None = None) -> Vat:
	"""The VAT regime of a billing month (`day`: its first day). The tax number is the one in force when the document is issued."""
	day = str(day)
	tax_day = str(issued_on or day)
	return Vat(_get(ledger, "vat_registered", day), _get(ledger, "prices_include_vat", day), _get(ledger, "vat_rate", day), _get(ledger, "flexsource_tax_id", tax_day))


def set_setting(ledger, key: str, value, *, effective_from: dt.date, today: dt.date, by: str, reason: str) -> dict:
	"""Record a change. Refused: an unknown key, a bad value, no reason, or (for a key that already has a value) a day before the 1st of
	next month; the tax number only needs to be dated today or later."""
	if key not in KEYS:
		raise SettingError(f"unknown setting {key!r}; one of {', '.join(KEYS)}")
	if len((reason or "").strip()) < 3:
		raise SettingError("a reason is required (it is kept with the change)")
	parsed = _parse(key, value)
	current = _get(ledger, key, effective_from.isoformat())  # what will be in force on that day if nothing is changed
	if current is not None and current != "" and parsed == current and type(parsed) is type(current):
		raise SettingError(f"{key} is already {show(parsed)} from {effective_from}: nothing to change")
	if ledger.platform_setting_rows(key):
		first_next = (today.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
		earliest = today if key in PRINTED_KEYS else today.replace(day=1) if key in RATE_KEYS else first_next
		if effective_from < earliest:
			raise SettingError(f"a change to {key} applies from {earliest} at the earliest (never to a month already begun)")
	rid = ledger.add_platform_setting(key, json.dumps(parsed), effective_from.isoformat(), by, reason.strip())
	return {"id": rid, "key": key, "value": parsed, "effective_from": effective_from.isoformat()}


LABELS = {"vat_registered": "VAT registered", "prices_include_vat": "Prices include VAT", "vat_rate": "VAT rate (%)", "flexsource_tax_id": "Tax number",
          "bank_name": "Bank", "bank_account_name": "Account name", "bank_account_number": "Account number", "wa_rate_utility": "WhatsApp rate, utility (US$)",
          "wa_rate_authentication": "WhatsApp rate, authentication (US$)", "wa_rate_marketing": "WhatsApp rate, marketing (US$)",
          "wa_rate_service": "WhatsApp rate, service (US$)", "usd_ngn_rate": "Naira per US dollar"}
VAT_KEYS = ("vat_registered", "prices_include_vat", "vat_rate")


def show(value) -> str:
	"""A stored value as a person reads it: no JSON quotes, yes or no for a switch, nothing for 'not set'."""
	if value is None or value == "":
		return "not set"
	if isinstance(value, bool):
		return "yes" if value else "no"
	if isinstance(value, float) and value == int(value):
		return str(int(value))
	return str(value)


def display_json(raw) -> str:
	try:
		return show(json.loads(raw))
	except (TypeError, ValueError):
		return str(raw)


def snapshot(ledger, month: dt.date, today: dt.date | None = None) -> dict:
	"""What is in force, and the full history, for the CLI and the console. The VAT keys are shown for the billing month `month` (they change only from the 1st
	of a month); the tax number, the bank details and the WhatsApp rates (including the dollar rate) apply from the day they were set, so they are shown as of
	`today`. `rows` lists every setting with the day its value applies from; `in_force` keeps the older, grouped shape."""
	today = today or dt.datetime.now(dt.UTC).date()
	vat = vat_for(ledger, month, today)
	rows = []
	for key in KEYS:
		day = month if key in VAT_KEYS else today
		row = ledger.platform_setting_row_at(key, str(day))
		value = json.loads(row["value"]) if row else KEYS[key][1]
		rows.append({"key": key, "label": LABELS[key], "value": show(value), "since": row["effective_from"] if row else "", "set": value not in (None, "")})
	return {"in_force": {**vat.as_dict(), "flexsource_tax_id": vat.tax_id or None,
	                     **{k: _get(ledger, k, str(today)) or None for k in KEYS if k.startswith("bank_")},
	                     **{k: _get(ledger, k, str(today)) for k in RATE_KEYS}},
	        "rows": rows,
	        "history": [{**{k: r[k] for k in ("id", "key", "effective_from", "by", "reason")}, "value": display_json(r["value"])} for r in ledger.platform_setting_rows()]}


def plain_text(snap: dict, today: dt.date) -> str:
	"""The same, for a person at the console's Actions page or a terminal."""
	lines = [f"In force today ({today})", ""]
	width = max(len(r["label"]) for r in snap["rows"])
	for r in snap["rows"]:
		lines.append(f"  {r['label']:<{width}}  {r['value']:<22}" + (f"  (from {r['since']})" if r["since"] else ""))
	lines += ["", "History (newest last)", ""]
	for h in snap["history"]:
		lines.append(f"  #{h['id']:<3} {h['key']:<24} {h['value']:<22} from {h['effective_from']}  by {h['by']}  {h['reason']}")
	return "\n".join(lines)


def this_month(now: dt.datetime | None = None) -> dt.date:
	"""The first day of the current billing month (Lagos)."""
	import zoneinfo

	return (now or dt.datetime.now(zoneinfo.ZoneInfo("Africa/Lagos"))).date().replace(day=1)


def vat_of(price_kobo: int, rate) -> int:
	"""The VAT on a price quoted before VAT, in kobo, rounded half up."""
	return int((Decimal(price_kobo) * Decimal(str(rate)) / 100).quantize(Decimal(1), ROUND_HALF_UP))


def gross_terms(terms: dict | None, vat: Vat) -> dict | None:
	"""A licence's terms with every price raised by the VAT the client will be debited, for what the client must prepay and keep."""
	if not terms or not vat.exclusive:
		return terms
	factor = Decimal(1) + Decimal(str(vat.rate)) / 100
	return {**terms, **{k: float((Decimal(str(terms[k])) * factor).quantize(Decimal("0.01"), ROUND_HALF_UP)) for k in MONEY_TERMS if k in terms}}
