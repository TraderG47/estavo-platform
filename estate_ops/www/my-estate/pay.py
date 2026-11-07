import frappe

from estate_ops.portal import accounts

no_cache = 1


def get_context(context):
	account = accounts.require_account(frappe.form_dict.get("customer"))
	customer = account["customer"]
	context.no_cache = 1
	context.account = account
	context.customer = customer
	context.customer_name = frappe.db.get_value("Customer", customer, "customer_name")
	context.update(pay_data(customer))
	return context


def pay_data(customer: str) -> dict:
	"""Outstanding invoices, split into occupant-billed and owner-billed charges where
	that can be told apart, and where to pay. A Customer who is both the Primary
	Resident and the owner (owner-occupier) has ONE account, so their charges are
	shown together as such."""
	invoices = frappe.get_all(
		"Sales Invoice",
		filters={"customer": customer, "docstatus": 1, "outstanding_amount": [">", 0]},
		fields=["name", "posting_date", "due_date", "outstanding_amount"],
		order_by="due_date asc",
	)
	is_occupant = bool(frappe.db.exists("Unit", {"occupant": customer}))
	is_owner = bool(frappe.db.exists("Building", {"owner_customer": customer}) or frappe.db.exists("Unit", {"owner_customer": customer}))
	kind = "Occupant and owner charges (one account)" if is_occupant and is_owner else "Owner-billed charges" if is_owner else "Occupant-billed charges"
	return {
		"invoices": invoices,
		"outstanding": sum(inv.outstanding_amount for inv in invoices),
		"charge_kind": kind,
		"payment": accounts.payment_instructions(customer),
	}
