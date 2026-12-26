"""WhatsApp usage and its charge (licence wallet spec section 6), kept on estavo-hooks so a site can never under-report it.

Meta prices each message by category (utility, authentication, marketing, service) and says so in the `pricing` of its status events. Every
status the hooks listener routes to a tenant is read here: a message Meta priced is recorded once (by its message id) with its day and category.
Only tenants whose number sits on **Flexsource's** WhatsApp Business Account are metered: an estate that holds its own WABA pays Meta itself.

Once a month closes, its usage is charged in arrears from the credit:
  billable messages, oldest first, less the licence's `whatsapp_allowance_per_month` (Annual: 500; the others none), each at the rate in force on its
  own day for its category, plus `whatsapp_margin_percent` (default 20). A free service conversation (Meta marks it not billable) is recorded and
  shown and costs nothing. A category without a rate on its day holds the month's charge back and raises an alert once; the month is charged when the
  rate is set. Every charge names the rate dates it used, so each statement shows its rate version."""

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


def rate_on(ledger, category: str, day: str):
	"""(Decimal naira per message, effective_from) in force for a category on a day, or None when no rate has been set."""
	rows = ledger.query("select value, effective_from from platform_settings where key = ? and effective_from <= ? order by effective_from desc, id desc limit 1",
	                    (f"wa_rate_{category}", day))
	return (Decimal(str(json.loads(rows[0]["value"]))), rows[0]["effective_from"]) if rows else None


def price_month(ledger, tenant: str, env: str, period: str, terms: dict | None, plan: str | None) -> dict:
	"""What a month's usage costs. {'counts': {category: n}, 'free': n, 'allowance_used': n, 'net': Decimal naira before VAT, 'rates': [dates],
	'missing': [categories without a rate], 'margin': percent}. `net` is None while any billed category lacks a rate."""
	terms = terms or {}
	margin = Decimal(str(terms.get("whatsapp_margin_percent", DEFAULT_MARGIN)))
	allowance = int(terms.get("whatsapp_allowance_per_month", ALLOWANCE_DEFAULTS.get(plan or "", 0)) or 0)
	rows = ledger.wa_usage_month(tenant, env, period)
	counts, free, used, total, rates, missing = {}, 0, 0, Decimal(0), set(), set()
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
		found = rate_on(ledger, row["category"], row["day"])
		if not found:
			missing.add(row["category"])
			continue
		rates.add(found[1])
		total += found[0] * billed
	net = None if missing else (total * (Decimal(100) + margin) / 100).quantize(Decimal("0.01"), ROUND_HALF_UP)
	return {"counts": counts, "free": free, "allowance_used": used, "net": net, "rates": sorted(rates), "missing": sorted(missing), "margin": float(margin)}


def reason(period: str, priced: dict) -> str:
	parts = [f"{n} {c}" for c, n in sorted(priced["counts"].items())]
	text = f"WhatsApp {period}: " + (", ".join(parts) if parts else "no billable messages")
	if priced["allowance_used"]:
		text += f"; {priced['allowance_used']} within the monthly allowance"
	if priced["free"]:
		text += f"; {priced['free']} free"
	return text + f"; margin {priced['margin']:g}%; rates from " + (", ".join(priced["rates"]) or "none")
