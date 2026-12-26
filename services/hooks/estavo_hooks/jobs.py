"""The licence credit's monthly jobs (licence wallet spec section 4), run by estavo-hooks' own loop in Africa/Lagos time.

Every posting carries a reference built from the month, so running a job again, late, or after a restart never doubles anything and a
missed run is made up the next time. The jobs, in the order they matter on the 1st at 00:30:
  - the onboarding fee, once, when the required prepayment has arrived;
  - the month's subscription, in advance, from the 1st after activation (Flow with a per-unit or flat basis; a rental business pays by
    sweep and by the offline debits, never a monthly charge);
  - for the month just closed: the unit true-up (Flow) or the overage (Annual and Own), on the peak the site reported;
  - from the 20th: a top-up request for the gap when the credit will not cover next month.
  - for every closed month, once: its statement and VAT invoice (statements.py).
  - for the month just closed: its WhatsApp usage, in arrears (wa_usage.py)."""

import datetime as dt
import zoneinfo

from estate_ops.licensing import billing

from estavo_hooks import licence as licence_mod
from estavo_hooks import platform_settings as ps
from estavo_hooks import renewals as renewals_mod
from estavo_hooks import statements as statements_mod
from estavo_hooks import wa_usage as wa_usage_mod
from estavo_hooks import wallet as wallet_mod

LAGOS = zoneinfo.ZoneInfo("Africa/Lagos")
RUN_AFTER = (0, 30)  # a month's debits are made from 00:30 on its 1st
TOPUP_DAY = 20


def lagos_now() -> dt.datetime:
	return dt.datetime.now(LAGOS)


def period_of(day: dt.date) -> str:
	return f"{day:%Y-%m}"


def first_of(period: str) -> dt.datetime:
	y, m = (int(x) for x in period.split("-"))
	return dt.datetime(y, m, 1, *RUN_AFTER, tzinfo=LAGOS)


def next_period(period: str) -> str:
	y, m = (int(x) for x in period.split("-"))
	return f"{y + (m == 12)}-{m % 12 + 1:02d}"


def previous_period(period: str) -> str:
	y, m = (int(x) for x in period.split("-"))
	return f"{y - (m == 1)}-{(m - 2) % 12 + 1:02d}"


def periods(start: str, end: str):
	"""Every month from `start` up to and including `end`."""
	p = start
	while p <= end:
		yield p
		p = next_period(p)


def activated_at(ledger, client: str, env: str, plan: str, terms: dict, payload: dict, vat=None) -> dt.datetime | None:
	"""When the Flow licence became active: the entry that brought the onboarding prepayments to the required amount (or, when nothing
	is required, the licence's start). None while the prepayment is short."""
	vat = vat or ps.vat_for(ledger, ps.this_month())
	required = billing.to_kobo(billing.required_prepayment(plan, ps.gross_terms(terms, vat)))
	if required <= 0:
		return dt.datetime.fromisoformat(payload["start"]).replace(hour=0, minute=0, tzinfo=LAGOS)
	running = 0
	for e in sorted(ledger.wallet_entries(client, env, 10_000, "onboarding_prepayment"), key=lambda e: e["id"]):
		running += e["amount"]
		if running >= required:
			return dt.datetime.fromtimestamp(e["at"], LAGOS)
	return None


def post(ledger, client, env, kind, category, naira, reference, reason, at=None) -> bool:
	if billing.to_kobo(naira) <= 0:
		return False
	return wallet_mod.post(ledger, client, env, kind, category, naira, reference=reference, reason=reason, by="job", at=at)[1]


def post_charge(ledger, client, env, category, naira, reference, reason, vat, now) -> bool:
	"""A charge, and with it (when VAT is added on top of the price) its VAT as an entry of its own, so statements and the invoice show
	both and reconcile. The VAT follows the regime of the month the charge is posted in."""
	created = post(ledger, client, env, "debit", category, naira, reference, reason, now.timestamp())
	if vat.exclusive and billing.to_kobo(naira) > 0:
		vat_kobo = ps.vat_of(billing.to_kobo(naira), vat.rate)
		if vat_kobo > 0 and (created or _posted_this_month(ledger, client, env, category, reference, now)):
			wallet_mod.post(ledger, client, env, "debit", "vat", billing.to_naira(vat_kobo), reference=f"{category}:{reference}", reason=f"VAT {vat.rate:g}% on {reason}", by="job", at=now.timestamp())
	return created


def _posted_this_month(ledger, client, env, category, reference, now) -> bool:
	"""A charge made earlier this month whose VAT entry is missing (a restart between the two) still gets its VAT; an older one never does."""
	rows = ledger.query("select at from wallet_entries where client = ? and environment = ? and category = ? and reference = ?", (client, env, category, reference))
	return bool(rows) and period_of(dt.datetime.fromtimestamp(rows[0]["at"], LAGOS).date()) == period_of(now.date())


def run_client(ledger, tenant: dict, env: str, payload: dict, now: dt.datetime) -> dict:
	"""All of one client's jobs as of `now` (Lagos time). Returns what was posted, for the log."""
	plan, terms, client = payload.get("plan"), payload.get("terms"), tenant["id"]
	done = {"onboarding_fee": 0, "subscription": [], "true_up": [], "overage": [], "whatsapp": [], "topup_request": None, "statements": []}
	if not terms or plan not in ("flow", "annual", "perpetual"):
		return done  # a licence from before plans: nothing to debit
	current = period_of(now.date())
	vat = ps.vat_for(ledger, now.date().replace(day=1))
	start_period = period_of(dt.date.fromisoformat(payload["start"]))
	active = None
	if plan == "flow":
		active = activated_at(ledger, client, env, plan, terms, payload, vat)
		if active is None:
			return done  # not activated: no fee, no subscription, no true-up
		fee = float(terms["onboarding_fee"])
		if fee > 0 and post_charge(ledger, client, env, "onboarding_fee", fee, "onboarding", "onboarding fee", vat, now):
			done["onboarding_fee"] = fee
	# the subscription, in advance, for every month whose 1st has come and that began after activation
	if plan == "flow" and terms["billing_basis"] in ("per_unit", "flat"):
		for p in periods(period_of(active.date()), current):
			if first_of(p) <= active or now < first_of(p):
				continue  # before activation, or its 1st at 00:30 has not come
			report = ledger.unit_report(client, env, p)
			amount = billing.expected_monthly_charge(plan, terms, report["count_on_first"] if report else None)
			if post_charge(ledger, client, env, "subscription", amount, p, f"subscription {p}", vat, now):
				done["subscription"].append((p, amount))
	# the month just closed: units above what the 1st debited (Flow) or above the licence (Annual and Own)
	first_period = period_of(active.date()) if active else start_period
	for p in periods(first_period, previous_period(current)):
		if now < first_of(next_period(p)):
			continue
		report = ledger.unit_report(client, env, p)
		if not report:
			continue
		category, amount = billing.month_end_extra(plan, terms, report["count_on_first"], report["peak"])
		if category and post_charge(ledger, client, env, category, amount, p, f"{category.replace('_', '-')} {p}: {report['count_on_first']} units on the 1st, peak {report['peak']}", vat, now):
			done[category].append((p, amount))
	# WhatsApp usage of each closed month, in arrears (spec 6). A category with no rate holds the month back, with one alert, until the rate is set.
	for p in periods(first_period, previous_period(current)):
		if now < first_of(next_period(p)):
			continue
		priced = wa_usage_mod.price_month(ledger, client, env, p, terms, plan)
		if not (priced["counts"] or priced["free"]):
			continue
		if priced["missing"]:
			ledger.alert_once("wa_rate_missing", client, env, p, f"The {p} WhatsApp charge is held: no rate for {', '.join(priced['missing'])} (platform-setting wa_rate_<category> in US dollars, usd_ngn_rate in naira per dollar).")
			continue
		if priced["net"] and post_charge(ledger, client, env, "whatsapp", float(priced["net"]), p, wa_usage_mod.reason(p, priced), vat, now):
			done["whatsapp"].append((p, float(priced["net"])))
	# every closed month gets its statement (and VAT invoice) once, after that day's debits have been posted
	first_at = ledger.first_wallet_at(client, env)
	if first_at is not None:
		for p in periods(period_of(dt.datetime.fromtimestamp(first_at, LAGOS).date()), previous_period(current)):
			if now >= first_of(next_period(p)):
				try:
					row, created = statements_mod.issue(ledger, client, env, p, client_name=tenant.get("display_name") or tenant["id"], now=now)
				except statements_mod.InvoiceHeld:
					# a Tax Invoice needs Flexsource's tax number: hold this month (and so the later ones, which keep their order) and say so
					ledger.alert_once("invoice_held", client, env, p, f"The {p} Tax Invoice is held: Flexsource's tax number is not set (platform-setting flexsource_tax_id).")
					done["statements_held"] = p
					break
				if created:
					done["statements"].append((p, row["invoice_number"]))
	# from the 20th: ask for the gap when the credit will not cover next month
	if now.day >= TOPUP_DAY and plan in ("flow", "annual", "perpetual"):
		gap = topup_gap(ledger, client, env, plan, ps.gross_terms(terms, vat))
		if gap > 0 and ledger.add_topup_request(client, env, period_of(now.date()), billing.to_kobo(gap)):
			done["topup_request"] = gap
	return done


def topup_gap(ledger, client: str, env: str, plan: str, terms: dict) -> float:
	"""What the client should add so the credit covers next month: the expected charge plus the buffer (Flow), or the metered costs a
	month brings (Annual and Own: nothing is charged ahead, so they are asked only when the credit is negative)."""
	balance = billing.to_naira(ledger.wallet_balance(client, env))
	report = ledger.unit_report(client, env)
	need = billing.target_balance(plan, terms, report["peak"] if report else None) if plan == "flow" else 0.0
	return round(max(0.0, need - balance), 2)


def run_all(hooks, now: dt.datetime | None = None) -> list:
	"""Every Paystack client on this bench. Safe to call as often as you like."""
	now = now or lagos_now()
	out = []
	for tenant in hooks.tenants().values():
		payload = licence_mod.payload(hooks.cfg, tenant)
		if not payload:
			continue
		env = hooks.env_of(tenant)
		done = run_client(hooks.ledger, tenant, env, payload, now)
		done["renewal_invoice"] = renewals_mod.issue_due(hooks.ledger, tenant["id"], env, payload.get("plan"), payload.get("terms"), payload,
		                                                  client_name=tenant.get("display_name") or tenant["id"], now=now)
		done["reminders"] = renewals_mod.remind_due(hooks.ledger, tenant["id"], env, now.date())
		done["receipts"] = statements_mod.issue_receipts(hooks.ledger, tenant["id"], env, client_name=tenant.get("display_name") or tenant["id"], now=now)
		out.append((tenant["id"], env, done))
	return out
