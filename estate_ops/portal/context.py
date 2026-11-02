import frappe
from frappe.utils import fmt_money

from estate_ops.estate_ops.utils.account_status import get_customer_account_status


def get_portal_customer():
	"""Resolves the logged-in Website User to their Contact + Customer.
	Redirects to login if there's no session; throws PermissionError if the
	user is logged in but isn't a resident (no linked Contact/Customer) —
	residents only ever see their own Customer's documents, nothing else."""
	if frappe.session.user == "Guest":
		frappe.redirect("/login?redirect-to=/my-estate")

	contact = frappe.db.get_value("Contact", {"user": frappe.session.user}, "name")
	customer = (
		frappe.db.get_value(
			"Dynamic Link",
			{"parenttype": "Contact", "parent": contact, "link_doctype": "Customer"},
			"link_name",
		)
		if contact
		else None
	)
	if not contact or not customer:
		frappe.throw("This login isn't linked to a resident account.", frappe.PermissionError)

	return contact, customer


def is_primary_occupant(contact, customer):
	"""Primary occupant = the Owner, or the main Tenant if the Owner doesn't
	live there — used to gate household-management UI."""
	rows = frappe.get_all(
		"Unit Occupant",
		filters={"contact": contact, "parenttype": "Unit"},
		fields=["parent", "role"],
	)
	for row in rows:
		unit = frappe.db.get_value("Unit", row.parent, ["owner", "occupant"], as_dict=True)
		if unit and unit.owner == customer and row.role == "Owner":
			return True
		if unit and unit.occupant == customer and row.role == "Tenant":
			return True
	return False


def get_dashboard_data(customer):
	status = get_customer_account_status(customer)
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
		limit_page_length=20,
	)
	payments = frappe.get_all(
		"Payment Entry",
		filters={"party_type": "Customer", "party": customer, "docstatus": 1},
		fields=["name", "posting_date", "paid_amount"],
		order_by="posting_date desc",
		limit_page_length=20,
	)
	issues = frappe.get_all(
		"Issue",
		filters={"customer": customer},
		fields=["name", "subject", "status", "opening_date"],
		order_by="opening_date desc",
		limit_page_length=20,
	)
	return {
		"status": status,
		"outstanding": fmt_money(outstanding),
		"invoices": invoices,
		"payments": payments,
		"issues": issues,
	}
