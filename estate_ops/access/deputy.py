"""The Deputy role (spec §1, §3) and the change of Primary Resident (spec §6).

A unit has one Primary Resident and, optionally, one Deputy. The Deputy has the Primary
Resident's household powers (portal login, billing commands, Issues, codes, ADD / REMOVE /
USERS) except: it cannot remove or demote the Primary Resident, and cannot appoint or
remove a Deputy. Special codes only if an Estate Administrator granted them separately. Billing
stays on the household's one Customer. The Deputy counts towards the authorised requesters.

Everything that changes a role goes through the Unit doctype (so the desk, WhatsApp and the
portal share one set of rules, the self-dealing guard and the audit stamps).
"""

import frappe
from frappe import _
from frappe.utils import now_datetime

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting
from estate_ops.estate_ops.doctype.unit.unit import is_active_row

STAFF = {"Estate Office", "Estate Administrator", "System Manager"}
MANAGER = {"Estate Administrator", "System Manager"}
MEMBER_ROLES = ("Household", "Staff")

NOT_VERIFIED = "{0} must first confirm their WhatsApp number before they can be made Deputy."
ALREADY = "This household already has a Deputy. Remove them first."


def actor_label(contact=None, via="desk") -> str:
	"""Who did it, for the audit stamp: the desk user, or the resident on WhatsApp/portal."""
	if contact:
		name = frappe.db.get_value("Contact", contact, "full_name") or contact
		return f"{name} (via {via})"
	user = frappe.session.user
	return (frappe.db.get_value("User", user, "full_name") or user) if user else "System"


def _row(unit, row_name):
	row = next((r for r in unit.occupants if r.name == row_name), None)
	if not row or not is_active_row(row):
		frappe.throw(_("That person is not an active member of this household."))
	return row


def current_deputy(unit):
	return next((r for r in unit.occupants if r.role == "Deputy" and is_active_row(r)), None)


def _set_role(row, role, by, reason=None):
	row.role = role
	row.role_changed_by, row.role_changed_on, row.role_change_reason = by[:140], now_datetime(), (reason or "")[:140]


def _save(unit):
	try:
		unit.save(ignore_permissions=True)
	except frappe.ValidationError as e:
		frappe.db.rollback()
		raise e


def appoint_deputy(unit_name: str, row_name: str, by: str):
	"""Makes a verified active Household/Staff member the Deputy. Returns their name."""
	unit = frappe.get_doc("Unit", unit_name)
	row = _row(unit, row_name)
	name = frappe.db.get_value("Contact", row.contact, "first_name") or row.contact
	if row.role == "Deputy":
		frappe.throw(_("{0} is already the Deputy.").format(name))
	if row.role not in MEMBER_ROLES:
		frappe.throw(_("The Primary Resident cannot be made Deputy."))
	if current_deputy(unit):
		frappe.throw(_(ALREADY))
	if not row.whatsapp_verified:
		frappe.throw(_(NOT_VERIFIED).format(name))
	row.can_generate_codes = 1  # a Deputy counts towards the authorised requesters
	_set_role(row, "Deputy", by)
	_save(unit)
	frappe.db.commit()
	return name


def remove_deputy(unit_name: str, by: str):
	"""Back to Household (keeps their code rights). Returns their name, or throws if none."""
	unit = frappe.get_doc("Unit", unit_name)
	row = current_deputy(unit)
	if not row:
		frappe.throw(_("This household has no Deputy."))
	name = frappe.db.get_value("Contact", row.contact, "first_name") or row.contact
	_set_role(row, "Household", by)
	_save(unit)
	frappe.db.commit()
	return name


@frappe.whitelist()
def appoint_from_desk(unit: str, row_name: str):
	"""Desk: Estate Office / Estate Administrator appoint a Deputy."""
	if not STAFF & set(frappe.get_roles()):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	return appoint_deputy(unit, row_name, actor_label())


@frappe.whitelist()
def remove_from_desk(unit: str):
	if not STAFF & set(frappe.get_roles()):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	return remove_deputy(unit, actor_label())


@frappe.whitelist()
def change_primary_resident(unit: str, row_name: str, reason: str):
	"""Estate Administrator only, with a reason. The chosen verified household member becomes the
	Primary Resident; the former Primary Resident becomes Deputy (not moved out) and keeps
	a portal login; any existing Deputy becomes Household and keeps their code rights.
	The Customer, invoices, balance, credit and status stay as they are. Everyone affected is
	told their new role (Unit.on_update). The self-dealing guard refuses an Estate Administrator who
	lives in this household."""
	if not MANAGER & set(frappe.get_roles()):
		frappe.throw(_("Changing the Primary Resident is an Estate Administrator action."), frappe.PermissionError)
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("A reason is required."))
	doc = frappe.get_doc("Unit", unit)
	chosen = _row(doc, row_name)
	old_primary = next((r for r in doc.occupants if r.role == "Primary Resident" and is_active_row(r)), None)
	if not old_primary:
		frappe.throw(_("This unit has no Primary Resident."))
	if chosen.name == old_primary.name:
		frappe.throw(_("That person is already the Primary Resident."))
	if not chosen.whatsapp_verified:
		frappe.throw(_(NOT_VERIFIED).format(frappe.db.get_value("Contact", chosen.contact, "first_name") or chosen.contact))
	by = actor_label()
	deputy = current_deputy(doc)
	if deputy and deputy.name != chosen.name:
		_set_role(deputy, "Household", by, reason)
	_set_role(old_primary, "Deputy", by, reason)
	old_primary.can_generate_codes = 1
	_set_role(chosen, "Primary Resident", by, reason)
	chosen.can_generate_codes = 1
	old_name = frappe.db.get_value("Contact", old_primary.contact, "full_name")
	new_name = frappe.db.get_value("Contact", chosen.contact, "full_name")
	doc.save()
	doc.add_comment("Info", f"Primary Resident changed from {old_name} to {new_name} by {by}. Reason: {reason}")
	frappe.db.commit()
	return {"unit": unit, "primary": chosen.contact, "deputy": old_primary.contact, "customer": chosen.customer}


# -- telling people ---------------------------------------------------------------------------


ROLE_EXPLANATION = {
	("Household", "Deputy"): "You can now manage the household and pay bills.",
	("Staff", "Deputy"): "You can now manage the household and pay bills.",
	(None, "Deputy"): "You can now manage the household and pay bills.",
	("Household", "Primary Resident"): "You now manage the household, its bills and its access codes.",
	("Staff", "Primary Resident"): "You now manage the household, its bills and its access codes.",
	("Deputy", "Primary Resident"): "You now manage the household, its bills and its access codes.",
	("Primary Resident", "Deputy"): "You can still manage the household and pay bills, but you are no longer the primary resident.",
	("Deputy", "Household"): "You are still part of the household, but you no longer manage it.",
}


def role_text(old, new):
	"""The one-line explanation for this change (the {{3}} of kingsbay_role_change), or None."""
	return ROLE_EXPLANATION.get((old, new))


def notify_role_changes(unit_doc, before):
	"""Unit.on_update: tell each person whose role changed (a new Deputy included)."""
	from estate_ops.utils.address import unit_address
	from estate_ops.whatsapp import notify

	previous = {r.name: r.role for r in before.occupants} if before else {}
	address = None
	for row in unit_doc.occupants:
		old = previous.get(row.name)
		if old == row.role or (old is None and row.role != "Deputy") or not row.contact:
			continue
		explanation = role_text(old, row.role)
		if explanation:
			address = address or unit_address(unit_doc.name)
			notify.enqueue_role_change(unit_doc.company, row.contact, address, row.role, explanation, ("Unit Occupant", row.name))
