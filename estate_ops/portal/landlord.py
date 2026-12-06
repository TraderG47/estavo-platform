"""Who is the landlord of which unit, and their portal (move-in/out addendum §5).

A unit's owner is the one recorded on the Unit, else the Building's. With `enable_landlord_portal` off, nothing here
widens who counts as a landlord: that stays "the Building's owner contact", WhatsApp only, as before.

A person who is only a Household or Staff member of the owner's own account is not a landlord because their Contact
happens to be linked to that Customer."""

import frappe
from frappe import _
from frappe.utils import today

from estate_ops.utils import lifecycle
from estate_ops.utils.address import unit_address

SWITCH = "enable_landlord_portal"


def _former(contact) -> bool:
	return frappe.db.get_value("Contact", contact, "estate_resident_status") == "Former Resident"


def effective_owner(unit: str) -> tuple:
	"""(owner customer, owner contact) of a unit: the Unit's own, else its Building's."""
	row = frappe.db.get_value("Unit", unit, ["owner_customer", "owner_contact", "building"], as_dict=True)
	if not row:
		return None, None
	building = row.building and frappe.db.get_value("Building", row.building, ["owner_customer", "owner_contact"], as_dict=True)
	customer = row.owner_customer or (building and building.owner_customer) or None
	contact = row.owner_contact
	if not contact and building and customer and building.owner_customer == customer:
		contact = building.owner_contact
	return customer, contact or None


def _only_a_member(contact, customer) -> bool:
	return bool(frappe.db.sql(
		"""select 1 from `tabUnit Occupant` where parenttype = 'Unit' and contact = %s and customer = %s
		and role in ('Household', 'Staff') and (active_to is null or active_to >= %s) limit 1""",
		(contact, customer, today()),
	))


def owned_units(contact: str) -> list:
	"""[{unit, company, customer}] this person is the landlord of, on estates with the landlord portal on."""
	if not contact or _former(contact):
		return []
	rows = frappe.db.sql(
		"""select u.name, u.company from `tabUnit` u left join `tabBuilding` b on b.name = u.building
		where u.owner_contact = %(c)s or b.owner_contact = %(c)s order by u.name""",
		{"c": contact},
		as_dict=True,
	)
	out = []
	for row in rows:
		customer, owner_contact = effective_owner(row.name)
		if owner_contact == contact and customer and not _only_a_member(contact, customer) and lifecycle.is_enabled(row.company, SWITCH):
			out.append(frappe._dict(unit=row.name, company=row.company, customer=customer))
	return out


def is_portal_landlord(contact: str) -> bool:
	return bool(owned_units(contact))


def require_owner_of(unit: str, user: str | None = None) -> tuple:
	"""(contact, owner customer) of the logged-in user for a unit they own. Refuses anyone else."""
	user = user or frappe.session.user
	company = frappe.db.get_value("Unit", unit, "company")
	lifecycle.require(company, SWITCH)
	for contact in contacts_of_user(user):
		for row in owned_units(contact):
			if row.unit == unit:
				return contact, row.customer
	frappe.throw(_("You don't have access to this record."), frappe.PermissionError)


def contacts_of_user(user: str) -> list:
	if not user or user == "Guest":
		return []
	return frappe.get_all("Contact", filters={"user": user}, pluck="name", order_by="creation asc")


def units_for_user(user: str | None = None) -> list:
	user = user or frappe.session.user
	seen, out = set(), []
	for contact in contacts_of_user(user):
		for row in owned_units(contact):
			if row.unit not in seen:
				seen.add(row.unit)
				row.contact = contact
				out.append(row)
	return out


def ensure_login(contact: str) -> str | None:
	"""The landlord's portal login, created (or re-enabled) when they ask for it."""
	from estate_ops.portal.website_users import ensure_website_user, is_staff_user

	units = owned_units(contact)
	user = frappe.db.get_value("Contact", contact, "user")
	if not units:
		return None
	if user and not is_staff_user(user) and frappe.db.get_value("User", user, "enabled"):
		return user
	return ensure_website_user(contact, units[0].customer)


def properties(user: str | None = None) -> list:
	"""What "My properties" shows, one entry per unit."""
	from estate_ops.billing import transfers
	from estate_ops.portal import moveout, ownership

	out = []
	for row in units_for_user(user):
		unit = frappe.db.get_value("Unit", row.unit, ["status", "occupant"], as_dict=True)
		debts = transfers.open_debts(row.customer, unit=row.unit)
		invoices = frappe.get_all("Sales Invoice", filters={"customer": row.customer, "unit": row.unit, "docstatus": 1,
			"outstanding_amount": [">", 0]}, fields=["name", "due_date", "outstanding_amount"], order_by="due_date asc")
		out.append(frappe._dict(
			unit=row.unit, address=unit_address(row.unit), status=unit.status, customer=row.customer,
			balance=sum(i.outstanding_amount for i in invoices) + sum(d.outstanding_amount for d in debts),
			invoices=invoices, debts=debts,
			awaiting=moveout.awaiting_for_unit(row.unit),
			change=ownership.state_for_owner(row.unit),
		))
	return out
