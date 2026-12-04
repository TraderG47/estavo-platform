"""Regroup a resident: move a person to another unit (Estate Manager action).

Ends one occupancy and starts another. It is *not* a move-out: the Contact stays
a current Resident and keeps their whole history (message logs, issues, codes
they created, invoices on their Customer). Their unused access codes for the old
unit are cancelled (Unit.on_update).
"""

import frappe
from frappe import _
from frappe.utils import add_days, today

from estate_ops.portal.archive import _stop_unit_subscriptions

REGROUP_ROLES = {"Estate Manager", "Estate President", "System Manager"}


@frappe.whitelist()
def regroup_resident(from_unit: str, row_name: str, to_unit: str, role: str = "Household"):
	if not REGROUP_ROLES & set(frappe.get_roles()):
		frappe.throw(_("Regrouping a resident is an Estate Manager action."), frappe.PermissionError)
	if role not in ("Primary Resident", "Household", "Staff"):
		frappe.throw(_("Role must be Primary Resident, Household or Staff."))
	if from_unit == to_unit:
		frappe.throw(_("Choose a different unit."))

	source = frappe.get_doc("Unit", from_unit)
	row = next((r for r in source.occupants if r.name == row_name), None)
	if not row:
		frappe.throw(_("Occupant row not found"))
	contact, customer = row.contact, row.customer
	was_primary, was_verified, had_codes = bool(row.is_primary), row.whatsapp_verified, row.can_generate_codes

	target = frappe.get_doc("Unit", to_unit)
	if role == "Primary Resident":
		new_customer = customer  # their own account moves with them
	else:
		primary = next((r for r in target.occupants if r.is_primary and not r.active_to), None)
		if not primary:
			frappe.throw(_("{0} has no Primary Resident yet: add one first.").format(to_unit))
		new_customer = primary.customer

	# 1. end the old occupancy
	row.active_to = add_days(today(), -1)
	row.can_generate_codes = 0
	row.can_generate_special_codes = 0
	source.save(ignore_permissions=True)
	if was_primary and customer:
		_stop_unit_subscriptions(from_unit, customer)

	# 2. start the new one (validation: exactly one Primary Resident per unit)
	target.append(
		"occupants",
		{
			"contact": contact,
			"customer": new_customer,
			"role": role,
			"active_from": today(),
			"whatsapp_verified": was_verified,  # same person, same number
			"can_generate_codes": had_codes if role != "Primary Resident" else 1,
		},
	)
	try:
		target.save(ignore_permissions=True)
	except frappe.ValidationError:
		if role == "Primary Resident":
			frappe.db.rollback()
			raise
		target.occupants[-1].can_generate_codes = 0  # household limit reached: rights are the Primary Resident's to grant
		target.save(ignore_permissions=True)
	frappe.db.commit()
	return {"ok": True, "contact": contact, "from_unit": from_unit, "to_unit": to_unit, "role": role}
