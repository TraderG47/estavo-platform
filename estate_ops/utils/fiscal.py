"""A fiscal year must exist for every month that is billed: ERPNext's setup makes only the current calendar year, so a client set up in December could not be billed on 1 January
(found in the go-live rehearsal, 31 Dec 2026: every unit failed with "not in any active Fiscal Year"). `ensure()` makes this year and the next, once, for every site; it runs after each
migrate and every day, so the year after the next one is always already there."""
import datetime as dt

import frappe


def ensure(years_ahead: int = 1, today=None) -> list:
	"""Create the missing calendar-year Fiscal Years from this year to this year + years_ahead. Returns the names made. A year that already exists, by name or by dates, is left alone."""
	made = []
	this = (today or dt.date.today()).year
	for year in range(this, this + years_ahead + 1):
		start, end = dt.date(year, 1, 1), dt.date(year, 12, 31)
		if frappe.db.exists("Fiscal Year", str(year)) or frappe.db.exists("Fiscal Year", {"year_start_date": start, "year_end_date": end}):
			continue
		doc = frappe.get_doc({"doctype": "Fiscal Year", "year": str(year), "year_start_date": start, "year_end_date": end})
		doc.flags.ignore_permissions = True
		doc.insert()
		made.append(doc.name)
	return made
