import frappe
from frappe import _
from frappe.utils import flt

ALLOWED = {"Estate Accountant", "Estate Manager", "Estate President", "System Manager", "Estate Auditor"}


def execute(filters=None):
	"""Month by month: what was billed, what was collected, and how much of it (LAWMA included)."""
	if not ALLOWED & set(frappe.get_roles()):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	filters = frappe._dict(filters or {})
	args = {"company": filters.get("company") or "%", "from_date": filters.from_date, "to_date": filters.to_date}
	billed = {
		r.m: flt(r.t)
		for r in frappe.db.sql(
			"""select date_format(posting_date, '%%Y-%%m') m, sum(base_grand_total) t from `tabSales Invoice`
			where docstatus = 1 and is_return = 0 and company like %(company)s and posting_date between %(from_date)s and %(to_date)s group by m""",
			args, as_dict=True,
		)
	}
	collected = {
		r.m: flt(r.t)
		for r in frappe.db.sql(
			"""select date_format(posting_date, '%%Y-%%m') m, sum(base_paid_amount) t from `tabPayment Entry`
			where docstatus = 1 and payment_type = 'Receive' and party_type = 'Customer' and company like %(company)s
			and posting_date between %(from_date)s and %(to_date)s group by m""",
			args, as_dict=True,
		)
	}
	columns = [
		{"label": _("Month"), "fieldname": "month", "fieldtype": "Data", "width": 110},
		{"label": _("Billed"), "fieldname": "billed", "fieldtype": "Currency", "width": 140},
		{"label": _("Collected"), "fieldname": "collected", "fieldtype": "Currency", "width": 140},
		{"label": _("Difference"), "fieldname": "difference", "fieldtype": "Currency", "width": 140},
		{"label": _("Collected %"), "fieldname": "percent", "fieldtype": "Percent", "width": 110},
	]
	data = []
	for month in sorted(set(billed) | set(collected)):
		b, c = billed.get(month, 0), collected.get(month, 0)
		data.append({"month": month, "billed": b, "collected": c, "difference": c - b, "percent": round(c * 100 / b, 1) if b else 0})
	return columns, data
