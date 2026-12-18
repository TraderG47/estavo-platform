"""Per-estate statement of online collections (spec 6): gross collected, Paystack's fees, Flexsource's share and the net
to the estate, by month, from the shares estavo-hooks recorded from Paystack's fees_split."""

import frappe
from frappe import _
from frappe.utils import add_months, get_first_day, getdate, today


def execute(filters=None):
	filters = frappe._dict(filters or {})
	start = getdate(filters.get("from_date") or get_first_day(add_months(today(), -11)))
	end = getdate(filters.get("to_date") or today())
	conditions = ["status = 'SUCCESS'", "date(resolved_on) between %(start)s and %(end)s"]
	if filters.get("company"):
		conditions.append("company = %(company)s")
	rows = frappe.db.sql(
		f"""select date_format(resolved_on, '%%Y-%%m') as month, company, count(*) as payments,
			sum(gross_amount) as gross, sum(ifnull(paystack_fee, 0)) as paystack_fee, sum(ifnull(flexsource_fee, 0)) as flexsource_fee,
			sum(case when ifnull(estate_share, 0) > 0 then estate_share else gross_amount - ifnull(paystack_fee, 0) - ifnull(flexsource_fee, 0) end) as net
		from `tabGateway Transaction` where {' and '.join(conditions)}
		group by month, company order by month, company""",
		{"start": start, "end": end, "company": filters.get("company")}, as_dict=True,
	)
	columns = [
		{"label": _("Month"), "fieldname": "month", "fieldtype": "Data", "width": 90},
		{"label": _("Estate"), "fieldname": "company", "fieldtype": "Link", "options": "Company", "width": 180},
		{"label": _("Payments"), "fieldname": "payments", "fieldtype": "Int", "width": 90},
		{"label": _("Gross collected"), "fieldname": "gross", "fieldtype": "Currency", "width": 140},
		{"label": _("Paystack fees"), "fieldname": "paystack_fee", "fieldtype": "Currency", "width": 130},
		{"label": _("Flexsource share"), "fieldname": "flexsource_fee", "fieldtype": "Currency", "width": 130},
		{"label": _("Net to the estate"), "fieldname": "net", "fieldtype": "Currency", "width": 150},
	]
	return columns, rows
