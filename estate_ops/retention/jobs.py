"""Retention (spec section 6): Former Resident records are kept for 10 years from
the move-out date. This only FLAGS records past the limit for review; it never
purges anything automatically."""

import frappe
from frappe.utils import add_years, today

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import DEFAULTS, get_setting


def retention_years(contact: str) -> int:
	"""From the Estate Settings of the estate the person last lived in (default 10)."""
	company = frappe.db.sql(
		"""select u.company from `tabUnit Occupant` uo join `tabUnit` u on u.name = uo.parent
		where uo.parenttype = 'Unit' and uo.contact = %s order by uo.modified desc limit 1""",
		contact,
	)
	years = company and get_setting(company[0][0], "former_resident_retention_years")
	return int(years or DEFAULTS["former_resident_retention_years"])


def retention_until(contact: str, move_out_date):
	return add_years(move_out_date, retention_years(contact)) if move_out_date else None


def flag_retention_due():
	"""Daily: Former Residents whose retention period (from the stored move-out
	date) has passed get `estate_retention_review_due` set, which the Former
	Residents report shows. Idempotent. Returns the newly flagged Contacts."""
	flagged = []
	for c in frappe.get_all(
		"Contact",
		filters={"estate_resident_status": "Former Resident", "estate_retention_review_due": 0, "estate_anonymised": 0, "estate_move_out_date": ["is", "set"]},
		fields=["name", "estate_move_out_date"],
	):
		if str(retention_until(c.name, c.estate_move_out_date)) <= today():
			frappe.db.set_value("Contact", c.name, "estate_retention_review_due", 1)
			flagged.append(c.name)
	if flagged:
		frappe.logger("estate_ops_retention", allow_site=True).info("flagged for retention review: %s", ", ".join(flagged))
	frappe.db.commit()
	return flagged
