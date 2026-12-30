"""A unit's occupancy status for the Rent module (rent spec section 3). It is derived, never typed in:

    Unavailable   under maintenance, in owner use or not lettable: the unit says so, with a reason and dates, and today is inside them
    Vacant        nothing else applies
    Occupied, Reserved, Notice served, Holding over follow from the lease records (`lease_status_on`)

`vacant_since` is set by the system when the unit last became vacant."""
import frappe
from frappe import _
from frappe.utils import getdate, today

UNAVAILABLE, VACANT, OCCUPIED, RESERVED, NOTICE, HOLDING = "Unavailable", "Vacant", "Occupied", "Reserved", "Notice served", "Holding over"


def lease_status_on(unit, day) -> str | None:
	"""Occupied, Notice served, Reserved or Holding over, from the unit's leases (rent spec section 12)."""
	rows = frappe.get_all("Lease", filters={"unit": unit.name, "status": ["in", ("Active", "Expiring", "Notice served", "Expired")]}, fields=["name", "status", "start_date", "end_date"])
	found = set()
	for r in rows:
		start, end = getdate(r.start_date), getdate(r.end_date)
		if r.status == "Notice served" and _quit_passed(r.name, day):
			found.add(HOLDING)  # the quit date passed and the renter has not moved out (R5a)
		elif start <= day <= end and r.status == "Notice served":
			found.add(NOTICE)
		elif start <= day <= end and r.status in ("Active", "Expiring"):
			found.add(OCCUPIED)
		elif start > day and r.status in ("Active", "Expiring"):
			found.add(RESERVED)
		elif r.status == "Expired" and day > end:
			found.add(HOLDING)
	for status in (NOTICE, OCCUPIED, RESERVED, HOLDING):
		if status in found:
			return status
	return None


def _quit_passed(lease_name: str, day) -> bool:
	quit_day = frappe.db.get_value("Quit Notice", {"lease": lease_name, "status": ["in", ("Served", "Acknowledged", "Holding over")]}, "quit_date")
	return bool(quit_day) and getdate(quit_day) < day


def status_of(unit, day=None) -> str:
	day = getdate(day or today())
	if unit.get("unavailable") and _inside(unit, day):
		return UNAVAILABLE
	return lease_status_on(unit, day) or VACANT


def _inside(unit, day) -> bool:
	start = getdate(unit.unavailable_from) if unit.get("unavailable_from") else None
	end = getdate(unit.unavailable_to) if unit.get("unavailable_to") else None
	return (start is None or start <= day) and (end is None or day <= end)


def validate(unit):
	"""An unavailable unit carries a reason and a start date; its end date, if any, is not before the start. Maintains `vacant_since`."""
	if unit.get("unavailable"):
		if not (unit.unavailable_reason or "").strip() or not unit.unavailable_from:
			frappe.throw(_("A unit marked unavailable needs a reason and a start date."))
		if unit.unavailable_to and getdate(unit.unavailable_to) < getdate(unit.unavailable_from):
			frappe.throw(_("The unavailable period ends before it starts."))
	if unit.get("asking_rent") and float(unit.asking_rent) < 0:
		frappe.throw(_("The asking rent cannot be negative."))
	if unit.get("asking_rent") and not unit.get("asking_frequency"):
		frappe.throw(_("Choose how often the asking rent is paid."))
	if status_of(unit) == VACANT:
		if not unit.get("vacant_since"):
			unit.vacant_since = today()
	elif unit.get("vacant_since"):
		unit.vacant_since = None
