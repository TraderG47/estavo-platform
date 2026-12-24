"""The invoices that are paid outside the prepaid credit (licence wallet spec sections 0 and 7).

  Annual:  the renewal invoice, `renewal_invoice_days` (30) before the term ends: a whole new term prepaid at the discount
           (annual_price x term_months / 12, less prepay_discount_percent).
  Own:     the maintenance invoice, 30 days before `maintenance_paid_until`: a year of annual_maintenance.
One invoice per client and period it covers, numbered in the same FLX-<year> sequence as the monthly ones, with VAT as the platform
settings say (platform_settings.py) and held, with an alert, while a Tax Invoice would have no tax number. The Master records the payment
(`invoice-paid`) and renews the licence; the credit is not involved."""

import datetime as dt
from decimal import ROUND_HALF_UP, Decimal

from estate_ops.licensing import billing, core

from estavo_hooks import platform_settings as ps
from estavo_hooks import statements as statements_mod

OWN_DAYS = 30  # Own has no renewal_invoice_days term: its maintenance is invoiced this long before it runs out


def due(plan: str | None, terms: dict | None, payload: dict, today: dt.date) -> dict | None:
	"""What should be invoiced now, or None: {kind, covers_from, covers_to, price_kobo, label}."""
	if not terms:
		return None
	if plan == "annual":
		end = dt.date.fromisoformat(payload["expiry"])
		months = int(terms["term_months"])
		if today < end - dt.timedelta(days=int(terms["renewal_invoice_days"])):
			return None
		start = end + dt.timedelta(days=1)
		year = Decimal(str(terms["annual_price"])) * months / 12
		price = billing.to_kobo(float((year * (100 - Decimal(str(terms["prepay_discount_percent"]))) / 100).quantize(Decimal("0.01"), ROUND_HALF_UP)))
		return {"kind": "renewal", "covers_from": start.isoformat(), "covers_to": core.add_months(start, months).isoformat(), "price_kobo": price,
		        "label": f"ESTAVO Annual: {months}-month renewal, prepaid"}
	if plan == "perpetual":
		until = terms.get("maintenance_paid_until")
		if not until:
			return None
		until = dt.date.fromisoformat(until)
		if today < until - dt.timedelta(days=OWN_DAYS):
			return None
		start = until + dt.timedelta(days=1)
		return {"kind": "maintenance", "covers_from": start.isoformat(), "covers_to": core.add_years(start, 1).isoformat(),
		        "price_kobo": billing.to_kobo(terms["annual_maintenance"]), "label": "ESTAVO Own: yearly maintenance"}
	return None


def build(ledger, due_: dict, client_name: str, client: str, environment: str, today: dt.date) -> tuple:
	"""(snapshot, vat): the invoice for what is due, with VAT as the settings were on the day it falls due."""
	vat = ps.vat_for(ledger, due_["covers_from"][:8] + "01", today)
	price = due_["price_kobo"]
	if not vat.registered:
		net, vat_amount, gross, title = price, 0, price, "Invoice"
	elif vat.inclusive:
		net, vat_amount = statements_mod.vat_split(price, vat.rate)
		gross, title = price, "Tax Invoice"
	else:
		net, vat_amount = price, ps.vat_of(price, vat.rate)
		gross, title = price + vat_amount, "Tax Invoice"
	invoice = {"title": title, "registered": vat.registered, "rate": str(vat.rate) if vat.registered else None, "prices_include_vat": vat.inclusive,
	           "tax_id": vat.tax_id if vat.registered else None, "gross": gross, "net": net, "vat": vat_amount,
	           "items": [{"label": due_["label"], "count": 1, "amount": price}]}
	snap = {"client": client, "client_name": client_name, "environment": environment, "period": f"{due_['covers_from']} to {due_['covers_to']}",
	        "heading": "Covers", "kind": due_["kind"], "covers_from": due_["covers_from"], "covers_to": due_["covers_to"],
	        "issued_on": today.isoformat(), "invoice": invoice}
	return snap, vat


def issue_due(ledger, client: str, environment: str, plan: str | None, terms: dict | None, payload: dict, *, client_name: str, now: dt.datetime) -> dict | None:
	"""Issue the invoice that has fallen due, once. Returns {number, kind, covers_from} when one was issued, {"held": ...} when a Tax
	Invoice waits for the tax number, else None."""
	d = due(plan, terms, payload, now.date())
	if not d or d["price_kobo"] <= 0:
		return None
	if ledger.query("select 1 from renewal_invoices where client = ? and environment = ? and kind = ? and covers_from = ?", (client, environment, d["kind"], d["covers_from"])):
		return None
	snap, vat = build(ledger, d, client_name, client, environment, now.date())
	if vat.registered and not vat.tax_id:
		ledger.alert_once("invoice_held", client, environment, f"{d['kind']}:{d['covers_from']}",
		                  f"The {d['kind']} invoice covering {d['covers_from']} is held: Flexsource's tax number is not set (platform-setting flexsource_tax_id).")
		return {"held": f"{d['kind']}:{d['covers_from']}"}
	row, created = ledger.issue_renewal_invoice(client, environment, d["kind"], d["covers_from"], snap, now.year)
	return {"number": row["number"], "kind": d["kind"], "covers_from": d["covers_from"]} if created else None


# -- paying an invoice: by card or transfer on Paystack (to Flexsource's main account, no split) or by bank transfer the Master records ----
INVOICE_RECEIPT_BASE = 1_000_000_000  # a receipt for an invoice payment is numbered in the receipts table at this offset plus the invoice's id


def settle(ledger, number: str, *, reference: str, by: str, now: dt.datetime) -> dict | None:
	"""An invoice has been paid (the Paystack webhook, the payer's return, or the Master's `invoice-paid`): record the payment once, issue
	its receipt once, and queue the licence's renewal once. Safe to call again for the same invoice."""
	import json

	row = ledger.renewal_invoice_by_number(number)
	if not row:
		return None
	snap = json.loads(row["snapshot"])
	gross = snap["invoice"]["gross"]
	recorded = ledger.record_invoice_payment(number, gross, reference, by)
	paid = ledger.invoice_payment(number)
	receipt, new_receipt = ledger.issue_receipt(
		INVOICE_RECEIPT_BASE + row["id"], row["client"], row["environment"],
		{"client": row["client"], "client_name": snap["client_name"], "environment": row["environment"], "amount": gross,
		 "paid_on": dt.datetime.fromtimestamp(paid["at"], statements_mod.LAGOS).strftime("%Y-%m-%d %H:%M"), "reference": paid["reference"],
		 "balance_after": None, "issued_on": now.strftime("%Y-%m-%d"), "invoice_number": number, "invoice_kind": row["kind"]}, now.year)
	queued = ledger.add_renewal_request(number, row["client"], row["environment"], row["kind"], snap["covers_from"], snap["covers_to"])
	return {"recorded": recorded, "receipt": receipt["number"], "receipt_new": new_receipt, "renewal_queued": queued}


# -- reminders for an unpaid invoice (Gabriel, 24 Dec): 14 days and 7 days before the term ends, on the day it ends, then "grace started" ---
STAGES = (("d14", 14), ("d7", 7), ("d0", 0), ("grace", -1))  # the days left at which each stage begins


def stage_for(term_end: dt.date, today: dt.date) -> str | None:
	"""The latest stage reached (None before 14 days out). A late look skips the stages it missed rather than sending them all at once."""
	left = (term_end - today).days
	reached = [name for name, days in STAGES if left <= days]
	return reached[-1] if reached else None


def remind_due(ledger, client: str, environment: str, today: dt.date) -> list:
	"""Record the stage each unpaid invoice has reached, once; the site sends the e-mail for what is recorded and still unpaid. Paid invoices
	get nothing, ever."""
	import json

	out = []
	for r in ledger.renewal_invoices(client, environment):
		if r["paid_at"] is not None:
			continue
		term_end = dt.date.fromisoformat(r["covers_from"]) - dt.timedelta(days=1)
		stage = stage_for(term_end, today)
		if stage and ledger.add_invoice_reminder(r["number"], stage):
			out.append((r["number"], stage))
	return out
