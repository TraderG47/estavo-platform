"""Vacant units (spec §8): unit, owner, vacant since (blank if never occupied), vacant charge (blank if none), last billed."""

import frappe
from frappe import _

from estate_ops.billing.monthly import VACANT_ITEM
from estate_ops.utils import ownership
from estate_ops.utils.address import unit_address

ROLES = ("Estate Administrator", "Estate President", "System Manager", "Finance Office", "Estate Office", "Auditor")


def execute(filters=None):
	frappe.only_for(ROLES)
	columns = [
		{"fieldname": "unit", "label": _("Unit"), "fieldtype": "Link", "options": "Unit", "width": 150},
		{"fieldname": "address", "label": _("Address"), "fieldtype": "Data", "width": 220},
		{"fieldname": "owner", "label": _("Owner"), "fieldtype": "Link", "options": "Customer", "width": 200},
		{"fieldname": "vacant_since", "label": _("Vacant since"), "fieldtype": "Date", "width": 110},
		{"fieldname": "vacant_charge", "label": _("Vacant charge (₦ per month)"), "fieldtype": "Currency", "width": 160},
		{"fieldname": "last_billed", "label": _("Last billed"), "fieldtype": "Data", "width": 130},
		{"fieldname": "result", "label": _("Billing"), "fieldtype": "Data", "width": 200},
	]
	rows = []
	# a short-let unit counts as occupied, so it is not listed; a plot is always vacant and can carry a charge
	for unit in frappe.get_all(
		"Unit", filters={"status": "Vacant", "is_short_let": 0}, fields=["name", "building", "vacant_charge"], order_by="name"
	):
		owner = ownership.effective_owner(unit.name)[0]
		ended = frappe.db.sql(
			"select max(active_to) from `tabUnit Occupant` where parent = %s and parenttype = 'Unit' and role = 'Primary Resident' and active_to is not null", unit.name
		)[0][0]
		last = frappe.db.sql(
			"""select max(s.billing_month) from `tabSales Invoice` s join `tabSales Invoice Item` i on i.parent = s.name
			where s.unit = %s and s.docstatus = 1 and i.item_code = %s""", (unit.name, VACANT_ITEM),
		)[0][0]
		amount = unit.vacant_charge or None
		if not amount:
			result = "Not charged (no amount)"
		elif ownership.occupant_services_only(unit.building):
			result = "Not charged (no owner expected)"
		elif not owner:
			result = "No billable owner"
		else:
			result = "Vacant – billed to owner"
		rows.append({"unit": unit.name, "address": unit_address(unit.name), "owner": owner, "vacant_since": ended, "vacant_charge": amount,
			"last_billed": last.strftime("%B %Y") if last else "", "result": result})
	return columns, rows
