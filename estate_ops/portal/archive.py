import frappe
from frappe.utils import today

from estate_ops.whatsapp.contacts import get_linked_customer

ARCHIVE_ROLES = {"Estate Office", "Estate Manager", "System Manager"}


@frappe.whitelist()
def archive_occupant(unit_name: str, row_name: str):
	"""Move-out action for a Unit Occupant row. Never deletes anything —
	sets active_to, disables (doesn't delete) their Website User, stops
	their Subscriptions for this unit, and disables their Customer only if
	nothing is owed. See docs/roles.md for the full cascade."""
	if not ARCHIVE_ROLES & set(frappe.get_roles()):
		frappe.throw("Not permitted", frappe.PermissionError)

	unit = frappe.get_doc("Unit", unit_name)
	row = next((r for r in unit.occupants if r.name == row_name), None)
	if not row:
		frappe.throw("Occupant row not found")

	row.active_to = today()
	row.can_generate_codes = 0
	unit.save(ignore_permissions=True)

	# Cancel their pending, unused Access Codes — the doctype doesn't exist
	# yet, so this is a documented no-op for now (see docs/roles.md). Once
	# it exists: cancel every undelivered/unused code where requested_by ==
	# row.contact.

	customer = get_linked_customer(row.contact)
	if not customer:
		return {"ok": True, "note": "No linked Customer — nothing further to do."}

	user = frappe.db.get_value("Contact", row.contact, "user")
	if user:
		frappe.db.set_value("User", user, "enabled", 0)

	_stop_unit_subscriptions(unit_name, customer)

	outstanding = (
		frappe.db.sql(
			"""
			select sum(outstanding_amount) from `tabSales Invoice`
			where customer = %s and docstatus = 1
			""",
			customer,
		)[0][0]
		or 0
	)
	customer_doc = frappe.get_doc("Customer", customer)
	customer_doc.moved_out = 1
	if outstanding <= 0:
		customer_doc.disabled = 1
	customer_doc.save(ignore_permissions=True)

	frappe.db.commit()
	return {
		"ok": True,
		"customer_disabled": outstanding <= 0,
		"outstanding": outstanding,
	}


def _stop_unit_subscriptions(unit_name: str, customer: str):
	subscriptions = frappe.get_all(
		"Subscription",
		filters={
			"unit": unit_name,
			"party_type": "Customer",
			"party": customer,
			"status": ["in", ["Trialing", "Active", "Grace Period", "Unpaid"]],
		},
		pluck="name",
	)
	for name in subscriptions:
		frappe.get_doc("Subscription", name).cancel_subscription()
