import frappe
from frappe.utils import add_days, today

from estate_ops.billing.credit import credit
from estate_ops.utils import lifecycle

MOVE_OUT_ROLES = {"Estate Administrator", "Estate Office", "System Manager"}


@frappe.whitelist()
def archive_occupant(unit_name: str, row_name: str):
	"""One-step Archive / Move Out, used only while the two-step move-out is switched off. Estate Administrator only.

	The person becomes a **Former Resident** (archived, nothing deleted) and
	immediately loses WhatsApp (their number is treated as unregistered), portal
	login, their unused access codes, their household rights and all future
	billing. Existing debt stays on record, flagged "Former resident, balance
	outstanding", and the Customer is disabled once it reaches zero. Records stay
	as read-only history. Retention clock: Contact.estate_move_out_date.

	Moving out the **Primary Resident** moves out the whole household (Deputy, Household
	and Staff) on the same date. Moving out a Deputy, Household or Staff member alone
	affects only them."""
	if not MOVE_OUT_ROLES & set(frappe.get_roles()):
		frappe.throw("Move-out is for the Estate Administrator and the Estate Office.", frappe.PermissionError)

	unit = frappe.get_doc("Unit", unit_name)
	if lifecycle.is_enabled(unit.company, "enable_two_step_moveout"):
		frappe.throw("Move-out has two steps: use Initiate Move Out, then Complete it on the Move Out Request.")
	row = next((r for r in unit.occupants if r.name == row_name), None)
	if not row:
		frappe.throw("Occupant row not found")
	from estate_ops.portal import moveout

	record = None
	if lifecycle.is_enabled(unit.company, "enable_exit_form"):
		record = moveout.record_single_step(unit, row)  # snapshot before anything ends
	result = move_out(unit, row, today())
	if record:
		record.insert(ignore_permissions=True)
	frappe.db.commit()
	if record:
		moveout._issue_exit_form(record.name)
	return result


def move_out(unit, row, move_date):
	"""The effect of a move-out, shared by the one-step action and a completed Move Out Request."""
	from estate_ops.access import hold

	unit_name = unit.name
	people = [(row.contact, row.customer, bool(row.is_primary))]
	if row.is_primary:
		# Moving out the Primary Resident moves out the whole household (Deputy, Household,
		# Staff): same date, every code cancelled, WhatsApp ended, portal logins disabled,
		# billing stopped. No promotion of the Deputy.
		people += [
			(r.contact, r.customer, False)
			for r in unit.occupants
			if r.name != row.name and r.contact and (not r.active_to or str(r.active_to) >= today())
		]
		hold.close_for_move_out(unit_name)
	outstanding, billed = 0, False
	for contact, customer, was_primary in people:
		owed = _archive_person(contact, customer, was_primary, unit_name, move_date)
		if was_primary:
			outstanding, billed = owed, bool(customer)

	contact, customer = people[0][0], people[0][1]
	return {
		"ok": True, "former_resident": contact, "household_moved_out": len(people) - 1,
		"customer_disabled": bool(billed and frappe.db.get_value("Customer", customer, "disabled")), "outstanding": outstanding,
	}


def _archive_person(contact, customer, was_primary, unit_name, move_date):
	"""One person leaves this unit. Normally they become a Former Resident: occupancy ended, WhatsApp and portal
	ended. Someone who also occupies another unit only leaves this one. Returns what the household Customer still
	owes (Primary Resident only, else 0)."""
	elsewhere = _occupies_another_unit(contact, unit_name)
	ended_units = _end_occupancies(contact, [unit_name] if elsewhere else None)
	if not elsewhere:
		frappe.db.set_value("Contact", contact, {"estate_resident_status": "Former Resident", "estate_move_out_date": move_date})
		user = frappe.db.get_value("Contact", contact, "user")
		if user and not _user_still_used_by_a_resident(user, contact):
			frappe.db.set_value("User", user, "enabled", 0)
			frappe.cache.hdel("home_page", user)
	outstanding = 0
	if customer and was_primary:
		# The Primary Resident's Customer is the billed account: stop billing it.
		for unit_name_ in ended_units:
			_stop_unit_subscriptions(unit_name_, customer)
		if not frappe.db.exists("Unit", {"occupant": customer}):  # still billed if the household keeps another unit
			frappe.db.set_value("Customer", customer, "moved_out", 1)
			outstanding = settle_moved_out_customer_if_cleared(customer)
	return outstanding


def _occupies_another_unit(contact, unit_name) -> bool:
	return bool(
		frappe.db.sql(
			"""select 1 from `tabUnit Occupant` where parenttype = 'Unit' and contact = %s and parent != %s
			and (active_to is null or active_to >= %s) limit 1""",
			(contact, unit_name, today()),
		)
	)


def _user_still_used_by_a_resident(user: str, leaving_contact: str) -> bool:
	"""A Website User can be shared (legacy data): never lock out another current resident."""
	for other in frappe.get_all("Contact", filters={"user": user, "name": ["!=", leaving_contact]}, pluck="name"):
		if frappe.db.get_value("Contact", other, "estate_resident_status") != "Former Resident" and frappe.db.exists(
			"Unit Occupant", {"contact": other, "parenttype": "Unit", "active_to": ["is", "not set"]}
		):
			return True
	return False


def _end_occupancies(contact: str, only_units: list | None = None) -> list:
	"""Ends this Contact's current Unit Occupant rows (all, or only in `only_units`; yesterday, so it takes effect
	immediately) and clears their code rights. Unit.on_update cancels their unused access codes. Returns the units."""
	names = frappe.db.sql(
		"""select distinct parent from `tabUnit Occupant`
		where parenttype = 'Unit' and contact = %s and (active_to is null or active_to >= %s)""",
		(contact, today()),
		pluck=True,
	)
	if only_units is not None:
		names = [n for n in names if n in only_units]
	for unit_name in names:
		unit = frappe.get_doc("Unit", unit_name)
		for r in unit.occupants:
			if r.contact == contact and (not r.active_to or str(r.active_to) >= today()):
				r.active_to = add_days(today(), -1)
				r.can_generate_codes = 0
				r.can_generate_special_codes = 0
		unit.save(ignore_permissions=True)
	return names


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
		# A former resident in credit keeps an open account until the office has dealt with the money.
		frappe.db.set_value("Customer", customer, {"disabled": 0 if credit(customer) > 0 else 1, "estate_former_resident_debt": 0})
	else:
		frappe.db.set_value("Customer", customer, "estate_former_resident_debt", 1)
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
