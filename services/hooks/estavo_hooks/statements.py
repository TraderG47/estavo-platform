"""Monthly statements and invoices for the prepaid subscription credit (licence wallet spec section 7).

A statement is the month's story of one client's credit: opening balance, what was debited, what was credited, closing balance, and it
reconciles to the kobo. The invoice covers the month's *charges* only (subscription, usage, onboarding fee, true-up, overage, offline
rent fees) and their VAT; sweeps, top-ups and prepayments are payments on account, and adjustments and refunds are not charges.

VAT follows Flexsource's platform settings (platform_settings.py), as they were in force for the month, and each invoice keeps what it was
issued with (the regime, the rate, the tax number):
  - registered, prices before VAT (the default): the credit was debited price + VAT (a `vat` entry beside each charge); the document is a
    "Tax Invoice" showing net, VAT and gross;
  - registered, prices include VAT: nothing was added; the VAT inside the price is shown (VAT = gross x rate / (100 + rate));
  - not registered: no VAT line anywhere, the document is an "Invoice".
A Tax Invoice is never issued with a blank tax number: `issue` raises InvoiceHeld, nothing is stored, and the job alerts and tries again.

Statements and invoice numbers are issued by estavo-hooks only (one sequence per year, `FLX-<year>-<serial>`), once per client, environment
and month, from a snapshot that is never edited afterwards. The PDF is drawn from the snapshot, so it never changes either."""

import datetime as dt
import html
import zoneinfo
from decimal import ROUND_HALF_UP, Decimal

LAGOS = zoneinfo.ZoneInfo("Africa/Lagos")

from estavo_hooks import platform_settings as ps


class InvoiceHeld(Exception):
	"""A Tax Invoice would have been issued without Flexsource's tax number."""


CHARGES = ("subscription", "whatsapp", "onboarding_fee", "true_up", "overage", "rent_fee_offline")
LABELS = {
	"subscription": "Subscription", "whatsapp": "WhatsApp usage", "onboarding_fee": "Onboarding fee", "true_up": "Unit true-up",
	"overage": "Units above the licence", "rent_fee_offline": "Rent fees settled offline", "refund": "Refund",
	"onboarding_prepayment": "Onboarding prepayment", "topup": "Top-ups", "sweep": "Share of residents' payments",
	"refund_reversal": "Refund reversals", "adjustment": "Adjustments", "vat": "VAT",
}
BILLER = {"name": "Flexsource Ltd", "line": "ESTAVO platform billing", "email": "billing@flexsourceltd.com"}  # the tax number is a platform setting


def window(period: str) -> tuple:
	"""[start, end) of a month in Lagos time, as timestamps."""
	y, m = (int(x) for x in period.split("-"))
	start = dt.datetime(y, m, 1, tzinfo=LAGOS)
	end = dt.datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=LAGOS)
	return start.timestamp(), end.timestamp()


def vat_split(gross_kobo: int, rate_percent) -> tuple:
	"""(net, vat) of a VAT-inclusive amount in kobo; the two always add up to the gross."""
	rate = Decimal(str(rate_percent))
	vat = int((Decimal(gross_kobo) * rate / (100 + rate)).quantize(Decimal(1), ROUND_HALF_UP))
	return gross_kobo - vat, vat


def build(ledger, client: str, environment: str, period: str, *, client_name: str, vat) -> dict:
	"""The month's statement as plain data (amounts in kobo). Raises if opening plus credits minus debits is not the closing balance."""
	start, end = window(period)
	opening = ledger.wallet_balance_before(client, environment, start)
	entries = ledger.wallet_window(client, environment, start, end)
	credits = sum(e["amount"] for e in entries if e["kind"] == "credit")
	debits = sum(e["amount"] for e in entries if e["kind"] == "debit")
	closing = opening + credits - debits
	if closing != ledger.wallet_balance_before(client, environment, end):
		raise ValueError(f"statement {client} {environment} {period} does not reconcile")
	groups = {}
	for e in entries:
		g = groups.setdefault((e["kind"], e["category"]), {"kind": e["kind"], "category": e["category"], "label": LABELS.get(e["category"], e["category"]), "count": 0, "amount": 0})
		g["count"] += 1
		g["amount"] += e["amount"]
	lines = [{**g} for g in sorted(groups.values(), key=lambda g: (g["kind"] != "debit", g["category"]))]
	items = [{"at": dt.datetime.fromtimestamp(e["at"], LAGOS).strftime("%Y-%m-%d %H:%M"), "kind": e["kind"], "category": e["category"],
	          "label": LABELS.get(e["category"], e["category"]), "reference": e["reference"], "reason": e["reason"], "amount": e["amount"]} for e in entries]
	charged = [g for g in lines if g["kind"] == "debit" and g["category"] in CHARGES]
	net_charges = sum(g["amount"] for g in charged)
	invoice = None
	if net_charges > 0:
		if not vat.registered:
			net, vat_amount, title, gross = net_charges, 0, "Invoice", net_charges
		elif vat.inclusive:
			net, vat_amount = vat_split(net_charges, vat.rate)
			title, gross = "Tax Invoice", net_charges
		else:
			net, vat_amount = net_charges, sum(g["amount"] for g in lines if g["kind"] == "debit" and g["category"] == "vat")
			title, gross = "Tax Invoice", net_charges + vat_amount
		invoice = {"title": title, "registered": vat.registered, "rate": str(vat.rate) if vat.registered else None, "prices_include_vat": vat.inclusive,
		           "tax_id": vat.tax_id if vat.registered else None, "gross": gross, "net": net, "vat": vat_amount,
		           "items": [{"label": g["label"], "count": g["count"], "amount": g["amount"]} for g in charged]}
	return {"client": client, "client_name": client_name, "environment": environment, "period": period,
	        "opening": opening, "closing": closing, "credits": credits, "debits": debits, "lines": lines, "entries": items, "invoice": invoice}


def issue(ledger, client: str, environment: str, period: str, *, client_name: str, now: dt.datetime | None = None) -> tuple:
	"""Issue the month's statement (and its invoice when there were charges). (row, created); again later changes nothing. Raises
	InvoiceHeld, storing nothing, when a Tax Invoice would carry no tax number."""
	now = now or dt.datetime.now(LAGOS)
	existing = ledger.statement(client, environment, period)
	if existing:
		return existing, False
	vat = ps.vat_for(ledger, f"{period}-01", now.date())
	snapshot = build(ledger, client, environment, period, client_name=client_name, vat=vat)
	if snapshot["invoice"] and vat.registered and not vat.tax_id:
		raise InvoiceHeld(f"{client} {period}")
	snapshot["issued_on"] = now.strftime("%Y-%m-%d")
	return ledger.issue_statement(client, environment, period, snapshot, now.year, bool(snapshot["invoice"]))


def receipt_snapshot(ledger, entry: dict, *, client_name: str, now: dt.datetime) -> dict:
	"""A receipt for one top-up: what was received, when, the payment's reference, and the credit it left. Not a tax invoice."""
	return {"client": entry["client"], "client_name": client_name, "environment": entry["environment"], "amount": entry["amount"],
	        "paid_on": dt.datetime.fromtimestamp(entry["at"], LAGOS).strftime("%Y-%m-%d %H:%M"), "reference": entry["reference"],
	        "balance_after": ledger.balance_through(entry["client"], entry["environment"], entry["id"]), "issued_on": now.strftime("%Y-%m-%d")}


def issue_receipts(ledger, client: str, environment: str, *, client_name: str, now: dt.datetime | None = None) -> list:
	"""Every top-up payment of the client that has no receipt yet gets one (once). Returns the numbers issued."""
	now = now or dt.datetime.now(LAGOS)
	out = []
	for entry in ledger.topups_without_receipt(client, environment):
		row, created = ledger.issue_receipt(entry["id"], client, environment, receipt_snapshot(ledger, entry, client_name=client_name, now=now), now.year)
		if created:
			out.append(row["number"])
	return out


def receipt_html(snap: dict) -> str:
	paid_invoice = snap.get("invoice_number")
	title = "Receipt for invoice payment" if paid_invoice else "Receipt for licence credit"
	rows = (f"<tr><td>Amount received</td><td class='n'>{naira(snap['amount'])}</td></tr>"
	        f"<tr><td>Date of payment</td><td class='n'>{_e(snap['paid_on'])}</td></tr>"
	        f"<tr><td>Payment reference</td><td class='n'>{_e(snap['reference'] or '-')}</td></tr>")
	if paid_invoice:
		rows += f"<tr class='total'><td>In payment of invoice</td><td class='n'>{_e(paid_invoice)}</td></tr>"
		note = "This is a receipt for the payment of the invoice named above."
	else:
		rows += f"<tr class='total'><td>Licence credit after this payment</td><td class='n'>{naira(snap['balance_after'])}</td></tr>"
		note = ("This is a receipt for a payment into your prepaid subscription credit. It is not a tax invoice: "
		        "the tax invoice for each month's charges is issued on the monthly statement.")
	return (f"<html><head><meta charset='utf-8'><style>{_CSS}</style></head><body>"
	        f"<div class='head'><div><h1>{title}</h1><div class='muted'>{_e(snap['number'])}</div></div>"
	        f"<div>{''.join('<div>' + _e(v) + '</div>' for v in BILLER.values())}</div></div>"
	        f"<h2>{_e(snap['client_name'])}</h2><div class='muted'>Issued {_e(snap['issued_on'])}</div>"
	        f"<table>{rows}</table><p class='muted'>{note}</p></body></html>")


def naira(kobo: int) -> str:
	return f"₦{kobo / 100:,.2f}"


def _e(text) -> str:
	return html.escape(str(text))


_CSS = """@page { size: A4; margin: 18mm 16mm }
body { font-family: sans-serif; font-size: 10pt; color: #111 } h1 { font-size: 16pt; margin: 0 } h2 { font-size: 11pt; margin: 14pt 0 4pt }
table { width: 100%; border-collapse: collapse } th, td { padding: 3pt 4pt; border-bottom: 0.5pt solid #bbb; text-align: left }
td.n, th.n { text-align: right } .head { display: flex; justify-content: space-between } .muted { color: #555 } .total td { font-weight: bold }"""


def _head(title: str, snap: dict, number: str = "", tax_id: str | None = None) -> str:
	biller = "".join(f"<div>{_e(v)}</div>" for v in (BILLER["name"], BILLER["line"], BILLER["email"], f"Tax ID: {tax_id}" if tax_id else "") if v)
	return (f"<div class='head'><div><h1>{_e(title)}</h1><div class='muted'>{_e(snap['period'])}"
	        f"{' · ' + _e(number) if number else ''}</div></div><div>{biller}</div></div>"
	        f"<h2>{_e(snap['client_name'])}</h2><div class='muted'>Issued {_e(snap.get('issued_on', ''))}</div>")


def statement_html(snap: dict) -> str:
	rows = "".join(f"<tr><td>{_e(g['label'])}{' (' + str(g['count']) + ')' if g['count'] > 1 else ''}</td><td class='n'>"
	               f"{'-' if g['kind'] == 'debit' else ''}{naira(g['amount'])}</td></tr>" for g in snap["lines"])
	detail = "".join(f"<tr><td>{_e(e['at'])}</td><td>{_e(e['label'])}</td><td>{_e(e['reference'] or e['reason'])}</td><td class='n'>"
	                 f"{'-' if e['kind'] == 'debit' else ''}{naira(e['amount'])}</td></tr>" for e in snap["entries"])
	inv = snap.get("invoice")
	note = f"<p class='muted'>{_e(inv['title'])} {_e(inv['number'])} covers this month's charges.</p>" if inv and inv.get("number") else ""
	return (f"<html><head><meta charset='utf-8'><style>{_CSS}</style></head><body>{_head('Statement of prepaid subscription credit', snap)}"
	        f"<h2>Summary</h2><table><tr><td>Opening balance</td><td class='n'>{naira(snap['opening'])}</td></tr>{rows}"
	        f"<tr class='total'><td>Closing balance</td><td class='n'>{naira(snap['closing'])}</td></tr></table>{note}"
	        f"<h2>Entries</h2><table><tr><th>Date</th><th>Entry</th><th>Reference</th><th class='n'>Amount</th></tr>{detail}</table>"
	        f"<p class='muted'>Sweeps, top-ups and prepayments are payments on account, not charges.</p></body></html>")


def invoice_html(snap: dict) -> str:
	inv = snap["invoice"]
	rows = "".join(f"<tr><td>{_e(i['label'])}{' (' + str(i['count']) + ')' if i['count'] > 1 else ''}</td><td class='n'>{naira(i['amount'])}</td></tr>" for i in inv["items"])
	if inv["registered"]:
		note = "Prices include VAT." if inv["prices_include_vat"] else ("Prices are before VAT." if snap.get("kind") else "Prices are before VAT; the VAT was debited with each charge.")
		tail = (f"<tr><td>Amount before VAT</td><td class='n'>{naira(inv['net'])}</td></tr>"
		        f"<tr><td>VAT at {_e(inv['rate'])}%</td><td class='n'>{naira(inv['vat'])}</td></tr>")
	else:
		note, tail = "", ""
	return (f"<html><head><meta charset='utf-8'><style>{_CSS}</style></head><body>{_head(inv['title'], snap, inv.get('number', ''), inv['tax_id'])}"
	        f"<h2>{_e(snap.get('heading') or 'Charges for')} {_e(snap['period'])}</h2><table><tr><th>Description</th><th class='n'>Amount</th></tr>{rows}{tail}"
	        f"<tr class='total'><td>Total</td><td class='n'>{naira(inv['gross'])}</td></tr></table>"
	        f"<p class='muted'>{_e(note)} {'Payable to Flexsource by bank transfer; quote the invoice number.' if snap.get('kind') else 'Paid from the client' + chr(39) + 's prepaid subscription credit when each charge was debited.'}</p></body></html>")


def pdf(markup: str) -> bytes:
	from weasyprint import HTML

	return HTML(string=markup).write_pdf()


def platform_report(ledger, period: str) -> dict:
	"""Flexsource's own books for a month, from the issued statements (kobo): the credit received from clients (a liability until it is
	debited), the charges recognised as income when debited, and the VAT payable on them. Received is the month's credit entries of every
	client; income and VAT are the issued invoices'."""
	import json

	received = income = vat = invoices = 0
	for row in ledger.statements(period=period):
		snap = json.loads(ledger.statement(row["client"], row["environment"], period)["snapshot"])
		received += sum(g["amount"] for g in snap["lines"] if g["kind"] == "credit")
		if snap.get("invoice"):
			income += snap["invoice"]["net"]
			vat += snap["invoice"]["vat"]
			invoices += 1
	return {"period": period, "credit_received_liability": received, "income_recognised": income, "vat_payable": vat, "invoices": invoices}
