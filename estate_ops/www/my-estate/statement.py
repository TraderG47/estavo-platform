import frappe

from estate_ops.portal import accounts, documents

no_cache = 1


def get_context(context):
	context.no_cache = 1
	account = accounts.require_account(frappe.form_dict.get("customer"))
	start, end = documents.parse_range(frappe.form_dict.get("from_date"), frappe.form_dict.get("to_date"))
	context.statement = documents.statement_data(account["customer"], start, end)
	context.account = account
	context.from_date, context.to_date = str(start), str(end)
	return context
