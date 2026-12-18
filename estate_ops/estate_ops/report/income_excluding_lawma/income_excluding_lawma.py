import frappe
from frappe import _
from frappe.utils import flt

ALLOWED = {"Finance Office", "Estate Administrator", "Estate President", "System Manager", "Auditor"}


def execute(filters=None):
	"""Estate income by month and income account. Only Income accounts are counted, so the LAWMA
	liability account (and the access-code liability account, if chosen) never appears."""
	if not ALLOWED & set(frappe.get_roles()):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	filters = frappe._dict(filters or {})
	columns = [
		{"label": _("Month"), "fieldname": "month", "fieldtype": "Data", "width": 110},
		{"label": _("Income account"), "fieldname": "account", "fieldtype": "Link", "options": "Account", "width": 260},
		{"label": _("Amount"), "fieldname": "amount", "fieldtype": "Currency", "width": 140},
	]
	rows = frappe.db.sql(
		"""select date_format(si.posting_date, '%%Y-%%m') month, sii.income_account account, sum(sii.base_net_amount) amount
		from `tabSales Invoice Item` sii join `tabSales Invoice` si on si.name = sii.parent
		join tabAccount a on a.name = sii.income_account
		where si.docstatus = 1 and a.root_type = 'Income' and si.company like %(company)s and si.posting_date between %(from_date)s and %(to_date)s
		group by month, account order by month, account""",
		{"company": filters.get("company") or "%", "from_date": filters.from_date, "to_date": filters.to_date}, as_dict=True,
	)
	for r in rows:
		r.amount = flt(r.amount)
	return columns, rows
