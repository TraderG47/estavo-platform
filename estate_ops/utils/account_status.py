import frappe
from frappe.utils import date_diff, today

DEFAULT_GRACE_DAYS = 14


def get_customer_account_status(customer):
	"""Returns 'Active', 'Grace', or 'Suspended' for a Customer.

	Shared between the WhatsApp STATUS command and (later) access code
	generation — do not duplicate this logic elsewhere. Not stored; computed
	fresh on every call from the Customer's own ledger, so it can never go
	stale.
	"""
	override = frappe.db.get_value("Customer", customer, "estate_status_override")
	if override == "Force Active":
		return "Active"
	if override == "Force Suspended":
		return "Suspended"

	oldest_overdue = frappe.db.sql(
		"""
		select company, due_date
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
		return "Active"

	row = oldest_overdue[0]
	grace_days = (
		frappe.db.get_value("Company", row.company, "grace_period_days")
		or DEFAULT_GRACE_DAYS
	)
	days_overdue = date_diff(today(), row.due_date)
	return "Suspended" if days_overdue > grace_days else "Grace"
