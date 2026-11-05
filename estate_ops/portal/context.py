import frappe
from frappe.utils import fmt_money

from estate_ops.utils.account_status import get_customer_account_status
from estate_ops.whatsapp.contacts import active_customer_for_contact


def get_portal_customer():
	"""Resolves the logged-in Website User to their Contact + Customer,
	via the same currently-active-occupancy lookup the WhatsApp webhook
	uses (not a generic Dynamic Link, which could be ambiguous if a
	Contact ever has more than one Customer relationship). Redirects to
	login if there's no session; throws PermissionError if the user is
	logged in but isn't a currently-active resident — residents only ever
	see their own Customer's documents, nothing else."""
	if frappe.session.user == "Guest":
		frappe.redirect("/login?redirect-to=/my-estate")

	contact = frappe.db.get_value("Contact", {"user": frappe.session.user}, "name")
	customer = active_customer_for_contact(contact) if contact else None
	if not contact or not customer:
		frappe.throw("This login isn't linked to a resident account.", frappe.PermissionError)
	if not is_primary_occupant(contact, customer):
		# The portal (balance, payments, household) is the Primary Resident's.
		frappe.throw("Portal access is available to the primary resident only.", frappe.PermissionError)

	return contact, customer


def is_primary_occupant(contact, customer):
	"""Reads the explicit is_primary flag on this Contact's active
	occupancy row for this Customer — used to gate household-management
	UI. (The flag itself is maintained on Unit Occupant, e.g. by Onboard
	Resident or set directly by estate staff.)"""
	return bool(
		frappe.db.get_value(
			"Unit Occupant",
			{"contact": contact, "customer": customer, "parenttype": "Unit"},
			"is_primary",
		)
	)


def get_dashboard_data(customer):
	status_result = get_customer_account_status(customer)
	status = status_result["status"]
	outstanding = (
		frappe.db.sql(
			"""
			select sum(outstanding_amount)
			from `tabSales Invoice`
			where customer = %s and docstatus = 1
			""",
			customer,
		)[0][0]
		or 0
	)
	invoices = frappe.get_all(
		"Sales Invoice",
		filters={"customer": customer, "docstatus": 1},
		fields=["name", "posting_date", "grand_total", "outstanding_amount"],
		order_by="posting_date desc",
		limit=20,
	)
	payments = frappe.get_all(
		"Payment Entry",
		filters={"party_type": "Customer", "party": customer, "docstatus": 1},
		fields=["name", "posting_date", "paid_amount"],
		order_by="posting_date desc",
		limit=20,
	)
	issues = frappe.get_all(
		"Issue",
		filters={"customer": customer},
		fields=["name", "subject", "status", "opening_date"],
		order_by="opening_date desc",
		limit=20,
	)
	return {
		"status": status,
		"outstanding": fmt_money(outstanding),
		"invoices": invoices,
		"payments": payments,
		"issues": issues,
	}
