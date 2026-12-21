import frappe

from estate_ops.payments import portal as payments_portal
from estate_ops.portal import accounts, pages
from estate_ops.utils import ownership

no_cache = 1


def get_context(context):
	account = accounts.require_account(frappe.form_dict.get("customer"))
	customer = account["customer"]
	context.no_cache = 1
	# the pay widget's POST (payments.portal.confirm) sends this as X-Frappe-CSRF-Token; without it a signed-in resident
	# got "Invalid Request" (20 Dec 2026)
	context.csrf_token = frappe.sessions.get_csrf_token()
	context.account, context.customer = account, customer
	context.customer_name = frappe.db.get_value("Customer", customer, "customer_name")
	context.update(pay_data(customer))
	context.gateway = payments_portal.page_state(customer)
	return context


def pay_data(customer: str) -> dict:
	"""Outstanding invoices, split into occupant-billed and owner-billed charges where
	that can be told apart, where to pay, and the amount screen's choices."""
	data = pages.pay_screen(customer)
	is_occupant = bool(frappe.db.exists("Unit", {"occupant": customer}))
	is_owner = bool(ownership.units_owned(customer) or frappe.db.exists("Building", {"owner_customer": customer}))
	data["charge_kind"] = "Occupant and owner charges (one account)" if is_occupant and is_owner else "Owner-billed charges" if is_owner else "Occupant-billed charges"
	return data
