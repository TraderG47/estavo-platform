"""Receipt and statement documents: HTML for the portal pages and the email PDFs."""

import frappe
from estate_ops.utils.money import naira
from frappe.utils import add_months, formatdate, getdate, today
from frappe.utils.pdf import get_pdf

from estate_ops.billing import transfers
from estate_ops.portal import accounts

STYLE = "<style>table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccc;padding:4px;text-align:left}</style>"


def authorised_receipt(payment: str) -> dict:
	"""Receipt data for a payment the logged-in user may see. A payment that doesn't
	exist and one that belongs to someone else are refused identically."""
	party = frappe.db.get_value("Payment Entry", {"name": payment or "", "docstatus": 1, "party_type": "Customer"}, "party")
	accounts.require_account(party or "\0")
	return receipt_data(payment)


def gateway_breakdown(pe) -> dict | None:
	"""For an online (gateway) payment: what was paid, the processing fee, VAT on it and the total
	transferred. Only the amount paid reduced what the unit owes. None for any other payment."""
	if not pe.get("gateway_transaction"):
		return None
	txn = frappe.db.get_value("Gateway Transaction", pe.gateway_transaction, ["net_amount", "base_fee", "fee_vat", "gross_amount", "payment_mode", "environment"], as_dict=True)
	if not txn:
		return None
	return {
		"net": naira(txn.net_amount), "fee": naira(txn.base_fee), "vat": naira(txn.fee_vat), "gross": naira(txn.gross_amount),
		"demo": txn.payment_mode == "Demo" or txn.environment == "sandbox", "net_value": txn.net_amount,
	}


def payment_references(pe) -> dict:
	"""The ids a payer can quote: our payment reference (<prefix>-...) and Paystack's transaction reference. A payment recorded
	by hand shows just its Reference No."""
	ours = pe.get("gateway_our_reference") or None
	theirs = pe.get("gateway_reference") if ours else None
	if ours and theirs == ours:
		theirs = None  # no Paystack id was ever received (found by the expiry check): do not show ours twice
	return {"ours": ours, "gateway": theirs, "reference": pe.reference_no or pe.name}


def reference_text(refs: dict) -> str:
	"""One line for messages: '<prefix>-... (Paystack REF...)' for an online payment, the Reference No otherwise."""
	if refs["ours"]:
		return refs["ours"] + (f" (Paystack {refs['gateway']})" if refs["gateway"] else "")
	return refs["reference"]


def receipt_data(payment: str) -> dict:
	pe = frappe.get_doc("Payment Entry", payment)
	if pe.docstatus != 1 or pe.party_type != "Customer":
		frappe.throw("Receipt not found.", frappe.DoesNotExistError)
	breakdown = gateway_breakdown(pe)
	return {
		"payment": pe.name,
		"breakdown": breakdown,
		"customer": pe.party,
		"customer_name": pe.party_name or frappe.db.get_value("Customer", pe.party, "customer_name"),
		"date": formatdate(pe.posting_date, "d MMM yyyy"),
		"amount": naira(pe.paid_amount, currency=pe.paid_from_account_currency or "NGN"),
		"reference": pe.reference_no or pe.name,
		"refs": payment_references(pe),
		"mode": pe.mode_of_payment,
		"company": pe.company,
		"invoices": [
			{"name": r.reference_name, "allocated": naira(r.allocated_amount)}
			for r in pe.references
			if r.reference_doctype == "Sales Invoice"
		],
	}


def receipt_html(data: dict) -> str:
	return frappe.render_template(
		STYLE
		+ """
		<h3>Payment Receipt</h3>
		<p>{{ d.company }}</p>
		<table>
			<tr><th>Receipt</th><td>{{ d.payment }}</td></tr>
			<tr><th>Received from</th><td>{{ d.customer_name }}</td></tr>
			<tr><th>Date</th><td>{{ d.date }}</td></tr>
			{% if d.breakdown %}
			<tr><th>Amount paid</th><td>{{ d.breakdown.net }}</td></tr>
			<tr><th>Payment processing fee</th><td>{{ d.breakdown.fee }}</td></tr>
			<tr><th>VAT on the fee</th><td>{{ d.breakdown.vat }}</td></tr>
			<tr><th>Total transferred</th><td>{{ d.breakdown.gross }}</td></tr>
			{% if d.breakdown.demo %}<tr><th colspan="2">DEMO - no real money</th></tr>{% endif %}
			{% else %}<tr><th>Amount</th><td>{{ d.amount }}</td></tr>{% endif %}
			{% if d.refs.ours %}
			<tr><th>Payment reference</th><td>{{ d.refs.ours }}</td></tr>
			{% if d.refs.gateway %}<tr><th>Paystack reference</th><td>{{ d.refs.gateway }}</td></tr>{% endif %}
			{% else %}<tr><th>Reference</th><td>{{ d.reference }}</td></tr>{% endif %}
			{% if d.mode %}<tr><th>Paid by</th><td>{{ d.mode }}</td></tr>{% endif %}
			{% for inv in d.invoices %}<tr><th>Applied to</th><td>{{ inv.name }} ({{ inv.allocated }})</td></tr>{% endfor %}
		</table>""",
		{"d": data},
	)


def receipt_pdf_bytes(payment: str) -> bytes:
	return get_pdf(receipt_html(receipt_data(payment)))


def statement_data(customer: str, from_date, to_date) -> dict:
	invoices = frappe.get_all(
		"Sales Invoice",
		filters={"customer": customer, "docstatus": 1, "posting_date": ["between", [from_date, to_date]]},
		fields=["name", "posting_date", "grand_total", "outstanding_amount"],
		order_by="posting_date asc",
	)
	payments = frappe.get_all(
		"Payment Entry",
		filters={"party_type": "Customer", "party": customer, "docstatus": 1, "posting_date": ["between", [from_date, to_date]]},
		fields=["name", "posting_date", "paid_amount", "reference_no", "gateway_our_reference", "gateway_reference"],
		order_by="posting_date asc",
	)
	for row in payments:
		row["refs"] = payment_references(row)
	for debt in transfers.open_debts(customer):  # a former tenant's balance, shown as an item on the owner's statement
		if getdate(from_date) <= getdate(debt.posting_date) <= getdate(to_date):
			invoices.append(frappe._dict(name=f"{debt.name} (former tenant balance, {debt.unit})", posting_date=debt.posting_date,
				grand_total=debt.grand_total, outstanding_amount=debt.outstanding_amount))
	return {
		"customer": customer,
		"customer_name": frappe.db.get_value("Customer", customer, "customer_name"),
		"from_date": getdate(from_date),
		"to_date": getdate(to_date),
		"invoices": invoices,
		"payments": payments,
	}


def statement_html(data: dict) -> str:
	return frappe.render_template(
		STYLE
		+ """
		<h3>Statement of Account</h3>
		<p>{{ d.customer_name }} &mdash; {{ d.from_date.strftime("%d %b %Y") }} to {{ d.to_date.strftime("%d %b %Y") }}</p>
		<h4>Invoices</h4>
		<table>
			<tr><th>Date</th><th>Invoice</th><th>Amount</th><th>Outstanding</th></tr>
			{% for row in d.invoices %}
			<tr><td>{{ row.posting_date }}</td><td>{{ row.name }}</td><td>{{ naira(row.grand_total) }}</td><td>{{ naira(row.outstanding_amount) }}</td></tr>
			{% else %}<tr><td colspan="4">No invoices in this period.</td></tr>{% endfor %}
		</table>
		<h4>Payments Received</h4>
		<table>
			<tr><th>Date</th><th>Reference</th><th>Amount</th></tr>
			{% for row in d.payments %}
			<tr><td>{{ row.posting_date }}</td><td>{{ row.name }}{% if row.refs.ours %}<br>{{ row.refs.ours }}{% if row.refs.gateway %}<br>Paystack: {{ row.refs.gateway }}{% endif %}{% else %}{% if row.refs.reference != row.name %}<br>Ref: {{ row.refs.reference }}{% endif %}{% endif %}</td><td>{{ naira(row.paid_amount) }}</td></tr>
			{% else %}<tr><td colspan="3">No payments in this period.</td></tr>{% endfor %}
		</table>""",
		{"d": data, "frappe": frappe},
	)


def statement_pdf_bytes(customer: str, from_date, to_date) -> bytes:
	return get_pdf(statement_html(statement_data(customer, from_date, to_date)))


def invoice_pdf_bytes(invoice: str) -> bytes:
	return get_pdf(frappe.get_print("Sales Invoice", invoice))


def default_range():
	return add_months(getdate(today()), -3), getdate(today())


def parse_range(from_date=None, to_date=None):
	default_from, default_to = default_range()
	try:
		start = getdate(from_date) if from_date else default_from
		end = getdate(to_date) if to_date else default_to
	except Exception:
		start, end = default_from, default_to
	return (start, end) if start <= end else (end, start)


def _send_pdf(pdf: bytes, filename: str):
	frappe.local.response.filename = filename
	frappe.local.response.filecontent = pdf
	frappe.local.response.type = "pdf"


@frappe.whitelist()
def receipt_pdf(payment: str):
	"""PDF download behind the receipt page. Same access rule as the page."""
	authorised_receipt(payment)
	_send_pdf(receipt_pdf_bytes(payment), f"Receipt-{payment}.pdf")


@frappe.whitelist()
def statement_pdf(customer: str = None, from_date: str = None, to_date: str = None):
	account = accounts.require_account(customer)
	start, end = parse_range(from_date, to_date)
	_send_pdf(statement_pdf_bytes(account["customer"], start, end), f"Statement-{account['customer']}-{end}.pdf")
