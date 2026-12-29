"""Rent held for owners: per owner and building, the rent collected offline, handed over, and still held (Q66)."""
import frappe
from frappe import _

from estate_ops.rentals import held


def execute(filters=None):
	frappe.only_for(held.READ)
	filters = frappe._dict(filters or {})
	company = filters.company or frappe.defaults.get_user_default("Company")
	columns = [
		{"fieldname": "owner", "label": _("Owner"), "fieldtype": "Link", "options": "Customer", "width": 220},
		{"fieldname": "building", "label": _("Building"), "fieldtype": "Link", "options": "Building", "width": 180},
		{"fieldname": "collected", "label": _("Collected offline (₦)"), "fieldtype": "Currency", "width": 150},
		{"fieldname": "handed_over", "label": _("Handed over (₦)"), "fieldtype": "Currency", "width": 150},
		{"fieldname": "held", "label": _("Still held (₦)"), "fieldtype": "Currency", "width": 150},
	]
	rows = held.held(company, filters.building) if company else []
	if filters.owner:
		rows = [r for r in rows if r["owner"] == filters.owner]
	if not filters.include_settled:
		rows = [r for r in rows if abs(r["held"]) >= 0.005]
	return columns, rows
