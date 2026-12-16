"""Contact Tags (spec addendum §1.2): the office tags people; every change is noted on the record (who, when)."""

import frappe

from estate_ops.announcements import rules


def _tags(doc) -> set:
	return {r.tag for r in doc.get("estate_tags") or []}


def check_and_log(doc, method=None):
	before = doc.get_doc_before_save()
	old, new = _tags(before) if before else set(), _tags(doc)
	if old == new:
		return
	rules.require_writer()
	if before:
		changes = [f"added {t}" for t in sorted(new - old)] + [f"removed {t}" for t in sorted(old - new)]
		doc.add_comment("Info", f"Tags: {', '.join(changes)}")


@frappe.whitelist()
def bulk_tag(contacts, tag: str, remove: int = 0) -> int:
	"""Add or remove one tag on many Contacts (list view action)."""
	rules.require_writer()
	changed = 0
	for name in frappe.parse_json(contacts):
		doc = frappe.get_doc("Contact", name)
		has = tag in _tags(doc)
		if bool(int(remove or 0)) != has:
			continue
		if int(remove or 0):
			doc.set("estate_tags", [r for r in doc.estate_tags if r.tag != tag])
		else:
			doc.append("estate_tags", {"tag": tag})
		doc.save()
		changed += 1
	return changed
