"""Short-let units (move-in/out addendum §2). The landlord, or the operator they name, is the unit's Primary Resident;
guests are never onboarded or moved out. Declaring one grants that person special-code rights."""

import frappe
from frappe import _
from frappe.utils import now_datetime

from estate_ops.portal import self_dealing
from estate_ops.utils import lifecycle
from estate_ops.utils import ownership

SWITCH = "enable_short_let"
MANAGERS = {"Estate Administrator", "Estate Office", "System Manager"}


def _primary(unit):
	from estate_ops.estate_ops.doctype.unit.unit import is_active_row

	return next((r for r in unit.occupants if r.role == "Primary Resident" and is_active_row(r)), None)


@frappe.whitelist()
def set_short_let(unit_name: str, value):
	if not MANAGERS & set(frappe.get_roles()):
		frappe.throw(_("Declaring a short-let is an Estate Administrator action."), frappe.PermissionError)
	unit = frappe.get_doc("Unit", unit_name, for_update=True)
	lifecycle.require(unit.company, SWITCH)
	self_dealing.check("Change short-let", [unit.occupant, ownership.effective_of(unit)[0]], "Unit", unit_name)
	wanted = bool(frappe.utils.cint(value))
	if wanted == bool(unit.is_short_let):
		return unit.is_short_let
	unit.flags.short_let_action = True
	if wanted:
		row = _primary(unit)
		if not row:
			frappe.throw(_("Record the landlord (or the operator the landlord names) as Primary Resident first."))
		unit.is_short_let, unit.short_let_contact = 1, row.contact
		unit.short_let_set_by, unit.short_let_set_on = frappe.session.user, now_datetime()
		unit.short_let_granted = int(not row.can_generate_special_codes)
		row.can_generate_special_codes = 1
	else:
		clear(unit)
	unit.save(ignore_permissions=True)
	unit.add_comment("Info", f"Short-let {'declared' if wanted else 'ended'}.")
	frappe.db.commit()
	return unit.is_short_let


def clear(unit):
	"""End the short-let; special-code rights it granted go with it."""
	if unit.short_let_granted:
		for row in unit.occupants:
			if row.contact == unit.short_let_contact:
				row.can_generate_special_codes = 0
	unit.is_short_let, unit.short_let_contact, unit.short_let_granted = 0, None, 0
	unit.short_let_set_by, unit.short_let_set_on = None, None


def apply_rules(unit):
	"""Unit.validate: the flag changes only through the action, and ends when that Primary Resident is no longer there."""
	before = unit.get_doc_before_save()
	was = int(before.is_short_let or 0) if before else 0
	if int(unit.is_short_let or 0) != was and not unit.flags.short_let_action:
		frappe.throw(_("Use the Short-let action to change this."), frappe.PermissionError)
	if unit.is_short_let:
		row = _primary(unit)
		if not row or row.contact != unit.short_let_contact:
			clear(unit)
