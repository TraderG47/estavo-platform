"""Arrival grace (move-in/out addendum §4): a new household is not billed for the month it arrives in.

A household is its Customer: its arrival is the earliest day it occupied any unit of the estate, so moving to another
unit (regroup) or changing the Primary Resident is not an arrival. Called "Arrival grace", never just "Grace"."""

import frappe
from frappe.utils import get_first_day, getdate

from estate_ops.utils import lifecycle


def arrived_on(company: str, customer: str):
	day = frappe.db.sql(
		"""select min(coalesce(uo.active_from, date(uo.creation))) from `tabUnit Occupant` uo
		join `tabUnit` u on u.name = uo.parent
		where uo.parenttype = 'Unit' and uo.customer = %s and u.company = %s""",
		(customer, company),
	)[0][0]
	return getdate(day) if day else None


def is_arrival_month(company: str, customer: str, month) -> bool:
	if not lifecycle.is_enabled(company, "enable_arrival_grace"):
		return False
	day = arrived_on(company, customer)
	return bool(day and get_first_day(day) == get_first_day(month))
