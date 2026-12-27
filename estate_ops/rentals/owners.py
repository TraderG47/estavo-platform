"""Building owners for the Rent module (rent spec section 3).

Ownership is always held at building level (a landlord who owns one flat has it registered as a building with one unit). A building lists its owners
as dated rows (`Building Owner`): the owner (a Customer), a share, a role (primary or co-owner), a start date and an optional end date. The rules,
checked whenever the Rent module is on for the building's estate and the building lists owners:

  * the shares of the owners active on any date add up to 100%;
  * exactly one owner is primary on any date;
  * an end date is not before its start date, and one owner's own rows never overlap;
  * a row is never deleted or edited once the building has been saved with it, except to end it (history is kept: a change of owner is a new row).

The building's single `owner_customer` (what the estate side reads) follows the primary owner active today, so billing and the portal keep working."""
import datetime as dt

import frappe
from frappe import _
from frappe.utils import add_days, getdate, today

FOREVER = dt.date(9999, 12, 31)
TOLERANCE = 0.005


def enabled(company: str) -> bool:
	from estate_ops import services

	try:
		return bool(services.service_enabled(company, "rentals"))
	except Exception:  # the entitlement machinery is not ready (install, tests of other things): the rules simply do not apply
		return False


def _bounds(row):
	start = getdate(row.start_date)
	return start, getdate(row.end_date) if row.end_date else FOREVER


def active_on(rows, day):
	"""The rows whose dates cover `day` (end dates inclusive)."""
	out = []
	for r in rows:
		start, end = _bounds(r)
		if start <= day <= end:
			out.append(r)
	return out


def check_rows(rows) -> list:
	"""The problems with a list of owner rows, in words; empty when they are fine. Pure: no database."""
	problems = []
	if not rows:
		return [_("A building let through the Rent module needs at least one owner.")]
	for r in rows:
		start, end = _bounds(r)
		if end < start:
			problems.append(_("Row {0}: the end date is before the start date.").format(r.idx))
		if not 0 < float(r.share_percent or 0) <= 100:
			problems.append(_("Row {0}: a share is between 0 and 100%.").format(r.idx))
	by_owner = {}
	for r in rows:
		by_owner.setdefault(r.owner_party, []).append(r)
	for owner, mine in by_owner.items():
		for i, a in enumerate(mine):
			for b in mine[i + 1:]:
				(s1, e1), (s2, e2) = _bounds(a), _bounds(b)
				if s1 <= e2 and s2 <= e1:
					problems.append(_("{0} appears twice for overlapping dates (rows {1} and {2}).").format(owner, a.idx, b.idx))
	# the shares and the primary only change on a row's start, or the day after a row's end: check each such date
	dates = set()
	for r in rows:
		start, end = _bounds(r)
		dates.add(start)
		if end != FOREVER:
			dates.add(end + dt.timedelta(days=1))
	for day in sorted(dates):
		here = active_on(rows, day)
		if not here:
			problems.append(_("From {0} the building has no owner.").format(day))
			continue
		total = sum(float(r.share_percent or 0) for r in here)
		if abs(total - 100) > TOLERANCE:
			problems.append(_("On {0} the owners' shares add up to {1}%, not 100%.").format(day, round(total, 2)))
		primaries = [r for r in here if r.role == "primary"]
		if len(primaries) != 1:
			problems.append(_("On {0} there must be exactly one primary owner (there are {1}).").format(day, len(primaries)))
	return list(dict.fromkeys(problems))


def validate(building):
	rows = building.get("owners") or []
	before = building.get_doc_before_save()
	before_rows = (before.get("owners") if before else None) or []
	if not (rows or before_rows) or not enabled(building.company):
		return  # an estate building that never had owner rows keeps working as it always did
	problems = (check_rows(rows) if rows else []) + _history_problems(before_rows, rows)
	if problems:
		frappe.throw("<br>".join(problems), title=_("Owners"))
	primary = primary_owner_on(rows, getdate(today()))
	if primary and building.owner_customer != primary:
		building.owner_customer = primary  # what the estate side reads follows the primary owner today


def _history_problems(old_rows, new_rows) -> list:
	"""A row that was saved is kept: it may only gain an end date. Anything else is a new row."""
	problems = []
	new_by_name = {r.name: r for r in new_rows if r.get("name")}
	for old in old_rows:
		now = new_by_name.get(old.name)
		if now is None:
			problems.append(_("An owner row cannot be deleted: end it with a date and add the new owner as a new row ({0}).").format(old.owner_party))
			continue
		for field in ("owner_party", "share_percent", "role", "start_date"):
			if str(old.get(field) or "") != str(now.get(field) or ""):
				problems.append(_("An owner row cannot be edited ({0}, {1}): end it and add a new row.").format(old.owner_party, field.replace("_", " ")))
		if old.end_date and str(old.end_date) != str(now.end_date or ""):
			problems.append(_("An ended owner row cannot be changed ({0}).").format(old.owner_party))
	return problems


def primary_owner_on(rows, day) -> str | None:
	primaries = [r for r in active_on(rows, day) if r.role == "primary"]
	return primaries[0].owner_party if len(primaries) == 1 else None


def owners_of(building: str, day=None) -> list:
	"""[{owner, share, role}] active on a day (today by default), for owner statements and notices."""
	day = getdate(day or today())
	rows = frappe.get_all("Building Owner", filters={"parent": building, "parenttype": "Building"}, fields=["owner_party", "share_percent", "role", "start_date", "end_date"])
	return [{"owner": r.owner_party, "share": float(r.share_percent), "role": r.role} for r in active_on(
		[frappe._dict(r, idx=0) for r in rows], day)]
