"""Ownership history of a Unit: who owned it, from when to when.

Written by code only (Unit.validate). A change of owner closes the open row and opens a new one; a unit that had no
row yet gets one for its former owner marked "start unknown" (no date is invented)."""

import frappe
from frappe.utils import getdate, today

FIELDS = ("owner_customer", "owner_contact", "from_date", "start_unknown", "to_date", "changed_by", "source", "source_request")


def _key(row) -> tuple:
	return tuple(str(row.get(f) or "") for f in FIELDS)


def protect(unit):
	"""Staff cannot edit the table: restore it from the saved copy; a new Unit starts with none."""
	before = unit.get_doc_before_save()
	if unit.flags.ownership_history_write:
		return
	saved = list(before.get("ownership_history") or []) if before else []
	if [_key(r) for r in unit.get("ownership_history") or []] != [_key(r) for r in saved]:
		unit.set("ownership_history", [r.as_dict() for r in saved])


def open_row(unit):
	return next((r for r in unit.get("ownership_history") or [] if not r.to_date), None)


def record(unit):
	"""Unit.validate: if the owner changed in this save, close the old row and open the new one."""
	before = unit.get_doc_before_save()
	change = unit.flags.ownership_change or {}
	unit.flags.ownership_change = None  # one save only
	new = unit.owner_customer or _building_owner(unit)
	old = (change.get("former") or before.owner_customer or _building_owner(unit)) if before else None
	if (old or None) == (new or None):
		return
	_change(unit, old, new, unit.owner_contact, change, bool(before))


def _building_owner(unit):
	return unit.building and frappe.db.get_value("Building", unit.building, "owner_customer") or None


def _change(unit, old, new, contact, change, existing):
	day = getdate(change.get("date") or today())
	who = frappe.session.user
	source = change.get("source") or ("Direct edit" if existing else "Unit created")
	current = open_row(unit)
	if current:
		current.to_date = day
	elif old:
		unit.append("ownership_history", {"owner_customer": old, "start_unknown": 1, "to_date": day, "changed_by": who,
			"source": "Backfill"})
	if new:
		unit.append("ownership_history", {"owner_customer": new, "owner_contact": contact, "from_date": day, "changed_by": who,
			"source": source, "source_request": change.get("request")})
