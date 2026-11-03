import frappe
from frappe.utils import today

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

	customer = row.customer
	row.active_to = today()
	row.can_generate_codes = 0
	unit.save(ignore_permissions=True)

	# Cancel their pending, unused Access Codes — the doctype doesn't exist
	# yet, so this is a documented no-op for now (see docs/roles.md). Once
	# it exists: cancel every undelivered/unused code where requested-by ==
	# row.contact.

	if not customer:
		return {"ok": True, "note": "No linked Customer — nothing further to do."}

	user = frappe.db.get_value("Contact", row.contact, "user")
	if user:
		frappe.db.set_value("User", user, "enabled", 0)

	_stop_unit_subscriptions(unit_name, customer)

	frappe.db.set_value("Customer", customer, "moved_out", 1)
	outstanding = settle_moved_out_customer_if_cleared(customer)

	frappe.db.commit()
	return {
		"ok": True,
		"customer_disabled": outstanding <= 0,
		"outstanding": outstanding,
	}


def settle_moved_out_customer_if_cleared(customer: str):
	"""Disables a moved-out Customer once their balance actually reaches
	zero — called right after archiving (in case it's already zero) and
	again from the Payment Entry on_submit hook (in case it clears later,
	e.g. a final payment after move-out)."""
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
	if outstanding <= 0:
		frappe.db.set_value("Customer", customer, "disabled", 1)
	return outstanding


def on_payment_entry_submit(doc, method=None):
	if doc.party_type != "Customer":
		return
	if frappe.db.get_value("Customer", doc.party, "moved_out"):
		settle_moved_out_customer_if_cleared(doc.party)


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
