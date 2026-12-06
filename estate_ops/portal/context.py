import frappe
from estate_ops.utils.money import naira

from estate_ops.billing import transfers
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

	# More than one Contact can point at the same Website User (a household's
	# members used to share the user derived from the household's Customer name).
	# Pick the Contact that is an active Primary Resident, never "whichever
	# Contact the database returns first".
	contacts = frappe.get_all("Contact", filters={"user": frappe.session.user}, pluck="name", order_by="creation asc")
	resident = None
	for contact in contacts:
		customer = active_customer_for_contact(contact)
		if not customer:
			continue
		resident = resident or (contact, customer)
		if is_key_resident(contact, customer):
			return contact, customer
	if resident:
		# The portal (balance, payments, household) is for the Primary Resident and the Deputy.
		frappe.throw("Portal access is available to the primary resident and the deputy only.", frappe.PermissionError)
	frappe.throw("This login isn't linked to a resident account.", frappe.PermissionError)


def is_primary_occupant(contact, customer):
	"""True if this Contact is, today, the Primary Resident of a unit under this
	Customer (role Primary Resident, current occupancy). Same definition the
	WhatsApp menus use (whatsapp/audience.py), so LOGIN/RESET and the portal agree."""
	from estate_ops.access.service import get_occupancy

	occ = get_occupancy(contact, customer)
	return bool(occ and occ.is_primary and occ.role == "Primary Resident")


def is_key_resident(contact, customer):
	"""Primary Resident or Deputy of a unit under this Customer (current occupancy): the two
	people who get a portal login."""
	from estate_ops.access.service import get_occupancy, is_key

	occ = get_occupancy(contact, customer)
	return bool(is_key(occ) and occ.whatsapp_verified)


def get_dashboard_data(customer):
	from estate_ops.utils.account_status import unit_of_customer

	status_result = get_customer_account_status(customer, unit_of_customer(customer))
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
	) + transfers.owed_by_journal(customer)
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
		"outstanding": naira(outstanding),
		"invoices": invoices,
		"payments": payments,
		"issues": issues,
	}
