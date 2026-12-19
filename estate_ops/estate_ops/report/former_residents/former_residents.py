import frappe
from frappe import _

from estate_ops.retention.jobs import retention_until

ALLOWED = {"Estate Administrator", "Estate President", "Estate Office", "Auditor", "System Manager"}


def execute(filters=None):
	if not ALLOWED & set(frappe.get_roles()):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	filters = frappe._dict(filters or {})
	conditions = {"estate_resident_status": "Former Resident"}
	if filters.review_due:
		conditions["estate_retention_review_due"] = 1
	contacts = frappe.get_list(
		"Contact",
		filters=conditions,
		fields=["name", "first_name", "last_name", "estate_move_out_date", "estate_retention_review_due", "estate_anonymised"],
		order_by="estate_move_out_date desc",
		limit_page_length=0,
	)
	data = []
	for c in contacts:
		if filters.from_date and (not c.estate_move_out_date or str(c.estate_move_out_date) < str(filters.from_date)):
			continue
		if filters.to_date and (not c.estate_move_out_date or str(c.estate_move_out_date) > str(filters.to_date)):
			continue
		occ = frappe.db.sql(
			"""select uo.parent unit, uo.customer, uo.role from `tabUnit Occupant` uo
			where uo.parenttype = 'Unit' and uo.contact = %s order by uo.modified desc limit 1""",
			c.name,
			as_dict=True,
		)
		unit, customer, role = (occ[0].unit, occ[0].customer, occ[0].role) if occ else (None, None, None)
		owed = 0
		if customer and frappe.db.get_value("Customer", customer, "estate_former_resident_debt"):
			owed = 1
		if filters.owing and not owed:
			continue
		data.append(
			{
				"contact": c.name,
				"former_unit": unit,
				"role": role,
				"customer": customer,
				"move_out_date": c.estate_move_out_date,
				"retention_until": retention_until(c.name, c.estate_move_out_date),
				"owing": "Former resident, balance outstanding" if owed else "",
				"review_due": c.estate_retention_review_due,
				"anonymised": c.estate_anonymised,
			}
		)
	columns = [
		{"label": _("Contact"), "fieldname": "contact", "fieldtype": "Link", "options": "Contact", "width": 170},
		{"label": _("Last unit"), "fieldname": "former_unit", "fieldtype": "Link", "options": "Unit", "width": 120},
		{"label": _("Role"), "fieldname": "role", "fieldtype": "Data", "width": 110},
		{"label": _("Customer"), "fieldname": "customer", "fieldtype": "Link", "options": "Customer", "width": 160},
		{"label": _("Move-out date"), "fieldname": "move_out_date", "fieldtype": "Date", "width": 110},
		{"label": _("Keep until"), "fieldname": "retention_until", "fieldtype": "Date", "width": 110},
		{"label": _("Balance"), "fieldname": "owing", "fieldtype": "Data", "width": 240},
		{"label": _("Retention review due"), "fieldname": "review_due", "fieldtype": "Check", "width": 130},
		{"label": _("Anonymised"), "fieldname": "anonymised", "fieldtype": "Check", "width": 100},
	]
	return columns, data
