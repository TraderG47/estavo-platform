import frappe
from frappe.utils import add_months, getdate, today
from frappe.utils.pdf import get_pdf


def get_receipt_pdf(customer: str):
	"""Returns (pdf_bytes, filename) for the customer's most recent
	submitted Payment Entry, or None if they have no payments on file."""
	payment_entry = frappe.db.get_value(
		"Payment Entry",
		{"party_type": "Customer", "party": customer, "docstatus": 1},
		"name",
		order_by="posting_date desc, creation desc",
	)
	if not payment_entry:
		return None

	html = frappe.get_print("Payment Entry", payment_entry)
	pdf_bytes = get_pdf(html)
	return pdf_bytes, f"{payment_entry}.pdf"


def get_statement_pdf(customer: str, months: int = 3):
	"""Builds a simple statement of account (invoices + payments) for the
	last `months` months and returns (pdf_bytes, filename)."""
	from_date = add_months(today(), -months)

	invoices = frappe.get_all(
		"Sales Invoice",
		filters={
			"customer": customer,
			"docstatus": 1,
			"posting_date": [">=", from_date],
		},
		fields=["name", "posting_date", "grand_total", "outstanding_amount"],
		order_by="posting_date asc",
	)
	payments = frappe.get_all(
		"Payment Entry",
		filters={
			"party_type": "Customer",
			"party": customer,
			"docstatus": 1,
			"posting_date": [">=", from_date],
		},
		fields=["name", "posting_date", "paid_amount"],
		order_by="posting_date asc",
	)

	customer_name = frappe.db.get_value("Customer", customer, "customer_name")
	html = frappe.render_template(
		"""
		<h3>Statement of Account</h3>
		<p>{{ customer_name }} &mdash; {{ from_date }} to {{ to_date }}</p>

		<h4>Invoices</h4>
		<table border="1" cellpadding="4" cellspacing="0" width="100%">
			<tr><th>Date</th><th>Invoice</th><th>Amount</th><th>Outstanding</th></tr>
			{% for row in invoices %}
			<tr>
				<td>{{ row.posting_date }}</td>
				<td>{{ row.name }}</td>
				<td>{{ frappe.utils.fmt_money(row.grand_total) }}</td>
				<td>{{ frappe.utils.fmt_money(row.outstanding_amount) }}</td>
			</tr>
			{% else %}
			<tr><td colspan="4">No invoices in this period.</td></tr>
			{% endfor %}
		</table>

		<h4>Payments Received</h4>
		<table border="1" cellpadding="4" cellspacing="0" width="100%">
			<tr><th>Date</th><th>Reference</th><th>Amount</th></tr>
			{% for row in payments %}
			<tr>
				<td>{{ row.posting_date }}</td>
				<td>{{ row.name }}</td>
				<td>{{ frappe.utils.fmt_money(row.paid_amount) }}</td>
			</tr>
			{% else %}
			<tr><td colspan="3">No payments in this period.</td></tr>
			{% endfor %}
		</table>
		""",
		{
			"customer_name": customer_name,
			"from_date": getdate(from_date).strftime("%d %b %Y"),
			"to_date": getdate(today()).strftime("%d %b %Y"),
			"invoices": invoices,
			"payments": payments,
			"frappe": frappe,
		},
	)
	pdf_bytes = get_pdf(html)
	return pdf_bytes, f"Statement-{customer}-{today()}.pdf"
