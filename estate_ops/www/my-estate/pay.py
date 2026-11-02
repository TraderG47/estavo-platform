import frappe

from estate_ops.portal.context import get_portal_customer

no_cache = 1


def get_context(context):
	_contact, customer = get_portal_customer()
	context.no_cache = 1
	context.customer = customer
	context.customer_name = frappe.db.get_value("Customer", customer, "customer_name")
	context.invoices = frappe.get_all(
		"Sales Invoice",
		filters={"customer": customer, "docstatus": 1, "outstanding_amount": [">", 0]},
		fields=["name", "posting_date", "due_date", "outstanding_amount"],
		order_by="due_date asc",
	)
	context.outstanding = sum(inv.outstanding_amount for inv in context.invoices)

	account_number, bank, account_name = frappe.db.get_value(
		"Customer",
		customer,
		["virtual_account_number", "virtual_account_bank", "virtual_account_name"],
	)
	context.virtual_account = (
		{"number": account_number, "bank": bank, "name": account_name} if account_number else None
	)
	return context
