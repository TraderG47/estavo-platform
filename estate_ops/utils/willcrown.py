"""The Willcrown Estate Community register (addendum §10.2): 6 apartment blocks, 104 flats, no Flat 13.

Run from `bench execute estate_ops.utils.willcrown.load --kwargs '{"dry_run": 1}'`. It creates only what is missing and never
touches an existing building or unit (no relabelling, no new charge settings, no owner). New flats start Vacant with no owner.
Each new flat carries what the first one (WCB3-FLAT-4) has: the Willcrown charge, and Monthly estate dues, the general
Access Code Service and LAWMA waived (Waive plus Active, never a 0 override). Returns the counts per building."""

import frappe

from estate_ops.utils.address import WILLCROWN_BLOCK

CHARGE = "Access Code Service - Willcrown Estate Community"
AMOUNT = 400
WAIVED = ("Monthly estate dues", "Access Code Service", "LAWMA Fee")
REASON = "Willcrown sub-community, access codes only"
# code, name, last flat number (flats 1-12, then 14 up: there is no 13)
BLOCKS = (("WCB1", "Tangerine", 17), ("WCB2", "Avocado", 17), ("WCB3", "Banana", 17), ("WCB4", "Coconut", 21), ("WCB5", "Lemon", 17), ("WCB6", "Orange", 21))


def flat_numbers(last: int) -> list:
	return [n for n in range(1, last + 1) if n != 13]


def charge_rows() -> list:
	rows = [{"fee": CHARGE, "amount_override": AMOUNT, "waive": 0, "active": 1, "reason": REASON}]
	return rows + [{"fee": fee, "amount_override": 0, "waive": 1, "active": 1, "reason": REASON} for fee in WAIVED]


@frappe.whitelist()
def load(dry_run=1) -> dict:
	"""{code: {"building": "created"|"existing", "flats": n, "created": n, "existing": n}, "total": n}. A dry run changes nothing."""
	frappe.only_for("System Manager")
	block = frappe.db.get_value("Block", WILLCROWN_BLOCK, ["name", "company"], as_dict=True)
	if not block:
		frappe.throw(f"Block {WILLCROWN_BLOCK!r} does not exist.")
	for fee in (CHARGE, *WAIVED):
		if not frappe.db.exists("Item", fee):
			frappe.throw(f"Item {fee!r} does not exist.")
	counts, total = {}, 0
	for code, name, last in BLOCKS:
		row = counts[code] = {"building": "existing", "flats": len(flat_numbers(last)), "created": 0, "existing": 0}
		if not frappe.db.exists("Building", code):
			row["building"] = "created"
			if not int(dry_run):
				frappe.get_doc({"doctype": "Building", "building_name": code, "display_name": name, "building_type": "Flats", "block": block.name, "company": block.company}).insert()
		for n in flat_numbers(last):
			unit = f"{code}-FLAT-{n}"
			if frappe.db.exists("Unit", unit):
				row["existing"] += 1
				continue
			row["created"] += 1
			if not int(dry_run):
				frappe.get_doc({"doctype": "Unit", "unit_name": unit, "unit_label": f"Flat {n}", "company": block.company, "building": code, "unit_type": "Flat", "charge_settings": charge_rows()}).insert()
		total += row["flats"]
	counts["total"] = total
	if not int(dry_run):
		frappe.db.commit()
	return counts
