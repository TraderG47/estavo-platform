"""Fill the Ownership history table of every Unit that has none, from what the system recorded.

Sources: approved Ownership Change Requests (effective date) and the Unit timeline comments "Owner changed from X to Y."
written by direct edits (the comment's date). Where nothing shows when an owner's time began, the row is marked "start
unknown": no date is invented. A unit whose recorded changes do not end at its current owner gets one open row for the
current owner, start unknown. Safe to run again: units that already have rows are skipped."""

import re

import frappe
from frappe.utils import getdate

DIRECT = re.compile(r"^Owner changed from (.+?) to (.+?)\.?$")


def execute(units=None):
	from estate_ops.portal import landlord

	if not frappe.db.exists("DocType", "Unit Ownership History"):
		return
	done = skipped = odd = 0
	for unit in units or frappe.get_all("Unit", pluck="name"):
		if frappe.db.exists("Unit Ownership History", {"parent": unit, "parenttype": "Unit"}):
			skipped += 1
			continue
		current = landlord.effective_owner(unit)
		if not current[0]:
			continue
		rows = _rows(unit, current)
		if rows is None:
			odd += 1
			rows = [_row(current[0], current[1], None, None, "Backfill", None, None)]
		for idx, row in enumerate(rows, 1):
			frappe.get_doc({"doctype": "Unit Ownership History", "parent": unit, "parenttype": "Unit",
				"parentfield": "ownership_history", "idx": idx, **row}).insert(ignore_permissions=True)
		done += 1
	print(f"ownership_history_backfill: {done} units filled, {skipped} already had rows, {odd} with an inconsistent record")


def _row(owner, contact, start, end, source, by, request):
	return {"owner_customer": owner, "owner_contact": contact, "from_date": start, "start_unknown": 0 if start else 1,
		"to_date": end, "changed_by": by, "source": source, "source_request": request}


def _events(unit) -> list:
	"""[(date, former, new, by, source, request)] oldest first."""
	events, approved = [], set()
	for r in frappe.get_all("Ownership Change Request", filters={"unit": unit, "status": "Approved"},
			fields=["name", "effective_date", "former_owner", "new_owner", "decided_by", "decided_on"]):
		approved.add((r.new_owner, getdate(r.decided_on) if r.decided_on else None))
		events.append((getdate(r.effective_date), r.former_owner, r.new_owner, r.decided_by, "Ownership Change Request", r.name))
	for c in frappe.get_all("Comment", filters={"reference_doctype": "Unit", "reference_name": unit, "comment_type": "Info"},
			fields=["content", "creation", "comment_email"]):
		match = DIRECT.match(re.sub(r"<[^>]+>", "", c.content or "").strip())
		if match:
			former, new = (None if x == "none" else x for x in match.groups())
			if (new, getdate(c.creation)) in approved:
				continue  # the approval's own comment, written by the same save: the request is the record
			events.append((getdate(c.creation), former, new, c.comment_email, "Direct edit", None))
	return sorted(events, key=lambda e: (e[0], e[5] or ""))


def _rows(unit, current):
	events = _events(unit)
	if not events:
		return [_row(current[0], current[1], None, None, "Backfill", None, None)]
	if events[-1][2] != current[0]:
		return None
	rows = []
	if events[0][1]:
		rows.append(_row(events[0][1], None, None, events[0][0], "Backfill", None, None))
	for i, (day, _former, new, by, source, request) in enumerate(events):
		end = events[i + 1][0] if i + 1 < len(events) else None
		rows.append(_row(new, current[1] if end is None else None, day, end, source, by, request))
	return rows
