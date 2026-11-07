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
	"""Statement of account (invoices + payments) for the last `months` months:
	(pdf_bytes, filename). Same document the portal statement page offers."""
	from estate_ops.portal import documents

	pdf_bytes = documents.statement_pdf_bytes(customer, add_months(today(), -months), today())
	return pdf_bytes, f"Statement-{customer}-{today()}.pdf"
