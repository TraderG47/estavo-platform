import frappe
from frappe.utils import date_diff, today

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting


def get_customer_account_status(customer):
	"""Returns a dict: {"status": "Active"|"Grace"|"Suspended",
	"oldest_overdue_invoice": name or None, "days_overdue": int or None}.

	Shared between the WhatsApp STATUS command and (later) access code
	generation — do not duplicate this logic elsewhere. Not stored; computed
	fresh on every call from the Customer's own ledger, so it can never go
	stale. Never uses Customer.disabled — that field blocks invoicing and
	payments entirely, which is a different thing from account status.
	"""
	override = frappe.db.get_value("Customer", customer, "estate_status_override")
	if override == "Force Active":
		return {"status": "Active", "oldest_overdue_invoice": None, "days_overdue": None}
	if override == "Force Suspended":
		return {"status": "Suspended", "oldest_overdue_invoice": None, "days_overdue": None}

	oldest_overdue = frappe.db.sql(
		"""
		select name, company, due_date
		from `tabSales Invoice`
		where customer = %s
			and docstatus = 1
			and outstanding_amount > 0
			and due_date < %s
		order by due_date asc
		limit 1
		""",
		(customer, today()),
		as_dict=True,
	)
	if not oldest_overdue:
		return {"status": "Active", "oldest_overdue_invoice": None, "days_overdue": None}

	row = oldest_overdue[0]
	grace_days = get_setting(row.company, "grace_days")
	days_overdue = date_diff(today(), row.due_date)
	status = "Suspended" if days_overdue > grace_days else "Grace"
	return {
		"status": status,
		"oldest_overdue_invoice": row.name,
		"days_overdue": days_overdue,
	}
