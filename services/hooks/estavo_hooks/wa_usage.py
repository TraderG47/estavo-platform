"""WhatsApp usage and its charge (licence wallet spec section 6), kept on estavo-hooks so a site can never under-report it.

Meta prices each message by category (utility, authentication, marketing, service) and says so in the `pricing` of its status events. Every
status the hooks listener routes to a tenant is read here: a message Meta priced is recorded once (by its message id) with its day and category.
Only tenants whose number sits on **Flexsource's** WhatsApp Business Account are metered: an estate that holds its own WABA pays Meta itself.

Once a month closes, its usage is charged in arrears from the credit:
  billable messages, oldest first, less the licence's `whatsapp_allowance_per_month` (Annual: 500; the others none), each at Meta's US-dollar rate
  for its category and the naira-per-dollar rate (`usd_ngn_rate`, what the bank actually charged on Meta's last payment) in force on its own day,
  plus `whatsapp_margin_percent` (default 20). A free service conversation (Meta marks it not billable) is recorded and shown and costs nothing. A
  category without a USD rate, or a day without an exchange rate, holds the month's charge back and raises an alert once; the month is charged when it
  is set. Every charge names the rates it used, so each statement line shows them."""

import datetime as dt
import json
import zoneinfo
from decimal import ROUND_HALF_UP, Decimal

LAGOS = zoneinfo.ZoneInfo("Africa/Lagos")
CATEGORIES = ("utility", "authentication", "marketing", "service")
DEFAULT_MARGIN = 20
ALLOWANCE_DEFAULTS = {"annual": 500}


def day_of(timestamp) -> str | None:
	try:
		return dt.datetime.fromtimestamp(int(timestamp), LAGOS).date().isoformat()
	except (TypeError, ValueError, OverflowError, OSError):
		return None


def usage_from_payload(tenants: dict, payload: dict) -> list:
	"""[(tenant id, wamid, day, category, billable, pricing_type)] for every priced status in a Meta payload. A change is attributed by its
	phone number id, exactly as the listener routes it; a change that names no number (a WABA-level event) is never counted."""
	out = []
	numbers = {str(t["whatsapp"]["phone_number_id"]): (tid, t) for tid, t in tenants.items() if tid != "__blocked__"}
	for entry in payload.get("entry") or []:
		for change in (entry.get("changes") or []) if isinstance(entry, dict) else []:
			value = change.get("value") if isinstance(change, dict) and isinstance(change.get("value"), dict) else {}
			meta = value.get("metadata") if isinstance(value.get("metadata"), dict) else {}
			found = numbers.get(str(meta.get("phone_number_id") or ""))
			if not found or found[1]["whatsapp"].get("waba") != "flexsource":
				continue
			for status in value.get("statuses") or []:
				pricing = status.get("pricing") if isinstance(status, dict) and isinstance(status.get("pricing"), dict) else None
				category = str((pricing or {}).get("category") or "").lower()
				day = day_of(status.get("timestamp")) if pricing else None
				if pricing and status.get("id") and category in CATEGORIES and day:
					out.append((found[0], str(status["id"]), day, category, bool(pricing.get("billable")),
					            str(pricing.get("type") or pricing.get("pricing_model") or "")))
	return out


def record(ledger, tenants: dict, env_of, payload: dict) -> int:
	"""Store the priced messages of a payload; returns how many were new."""
	new = 0
	for tid, wamid, day, category, billable, ptype in usage_from_payload(tenants, payload):
		if ledger.add_wa_usage(tid, env_of(tenants[tid]), wamid, day, category, billable, ptype):
			new += 1
	return new


def _setting_on(ledger, key: str, day: str):
	rows = ledger.query("select value, effective_from from platform_settings where key = ? and effective_from <= ? order by effective_from desc, id desc limit 1", (key, day))
	return (Decimal(str(json.loads(rows[0]["value"]))), rows[0]["effective_from"]) if rows else None


def rate_on(ledger, category: str, day: str):
	"""(Decimal US dollars per message, effective_from) in force for a category on a day, or None when no rate has been set."""
	return _setting_on(ledger, f"wa_rate_{category}", day)


def fx_on(ledger, day: str):
	"""(Decimal naira per US dollar, effective_from) in force on a day, or None."""
	return _setting_on(ledger, "usd_ngn_rate", day)


def price_month(ledger, tenant: str, env: str, period: str, terms: dict | None, plan: str | None) -> dict:
	"""What a month's usage costs. {'counts': {category: n}, 'free': n, 'allowance_used': n, 'net': Decimal naira before VAT, 'usd': Decimal dollars
	before the margin, 'rates': ["utility USD 0.0200 from 2027-01-01", "USD/NGN 1650 from 2027-02-01", ...] (the rates used, for the statement line),
	'missing': [what has no rate: a category, or usd_ngn_rate], 'margin': percent}. `net` is None while any billed message lacks a USD rate or an
	exchange rate on its day. Each message is priced at its category's USD rate and the exchange rate in force on its own day."""
	terms = terms or {}
	margin = Decimal(str(terms.get("whatsapp_margin_percent", DEFAULT_MARGIN)))
	allowance = int(terms.get("whatsapp_allowance_per_month", ALLOWANCE_DEFAULTS.get(plan or "", 0)) or 0)
	rows = ledger.wa_usage_month(tenant, env, period)
	counts, free, used, usd, naira, rates, missing = {}, 0, 0, Decimal(0), Decimal(0), set(), set()
	remaining = allowance
	for row in rows:  # oldest day first, so the allowance is used up in the order the messages were sent
		n = row["n"]
		if not row["billable"]:
			free += n
			continue
		counts[row["category"]] = counts.get(row["category"], 0) + n
		covered = min(remaining, n)
		remaining -= covered
		used += covered
		billed = n - covered
		if billed <= 0:
			continue
		found, fx = rate_on(ledger, row["category"], row["day"]), fx_on(ledger, row["day"])
		if not found:
			missing.add(row["category"])
		if not fx:
			missing.add("usd_ngn_rate")
		if not found or not fx:
			continue
		rates.add(f"{row['category']} USD {found[0].normalize():f} from {found[1]}")
		rates.add(f"USD/NGN {fx[0].normalize():f} from {fx[1]}")
		usd += found[0] * billed
		naira += found[0] * billed * fx[0]
	net = None if missing else (naira * (Decimal(100) + margin) / 100).quantize(Decimal("0.01"), ROUND_HALF_UP)
	return {"counts": counts, "free": free, "allowance_used": used, "net": net, "usd": usd, "rates": sorted(rates), "missing": sorted(missing), "margin": float(margin)}


def reason(period: str, priced: dict) -> str:
	parts = [f"{n} {c}" for c, n in sorted(priced["counts"].items())]
	text = f"WhatsApp {period}: " + (", ".join(parts) if parts else "no billable messages")
	if priced["allowance_used"]:
		text += f"; {priced['allowance_used']} within the monthly allowance"
	if priced["free"]:
		text += f"; {priced['free']} free"
	return text + f"; margin {priced['margin']:g}%; rates: " + ("; ".join(priced["rates"]) or "none")
