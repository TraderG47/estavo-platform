"""Advance payments and credit (spec §8).

Anything a Customer pays beyond what is owed stays on the account as an *unallocated
advance* on the Payment Entry. ERPNext books that against the customer's receivable
account, never to income, so nothing is income on the day it is received. On the 1st,
each month's new invoices are settled from that credit automatically, estate charges
first and then LAWMA (the same order as every other unallocated payment)."""

import frappe
from frappe.utils import add_months, flt, get_first_day, get_last_day, getdate, today


def credit(customer: str) -> float:
	"""Unallocated advance held for this Customer."""
	return flt(
		frappe.db.sql(
			"""select sum(unallocated_amount) from `tabPayment Entry`
			where docstatus = 1 and party_type = 'Customer' and party = %s and payment_type = 'Receive'""",
			customer,
		)[0][0]
	)


def monthly_total(customer: str) -> float:
	"""What this Customer is billed each month, across every unit they pay for."""
	from estate_ops.billing.monthly import fee_lines
	from estate_ops.utils import billing

	total = 0.0
	units = set(frappe.get_all("Unit", filters={"occupant": customer}, pluck="name")) | set(
		frappe.get_all("Unit", filters={"owner_customer": customer}, pluck="name")
	)
	for name in units:
		unit = frappe.get_doc("Unit", name)
		if not frappe.db.exists("Estate Settings", unit.company):
			continue
		settings = frappe.get_cached_doc("Estate Settings", unit.company)
		for line in fee_lines(unit, settings):
			if billing.billed_customer(unit.name, line["billed_party"]) == customer:
				total += flt(line["amount"])
	return total


def months_covered(customer: str) -> int:
	monthly = monthly_total(customer)
	return int(credit(customer) // monthly) if monthly > 0 else 0


def covers_to(customer: str, day=None):
	"""Last day of the last month whose bill the credit fully covers (bills are raised on
	the 1st, so the first one it meets is next month's), or None."""
	n = months_covered(customer)
	if n <= 0:
		return None
	return get_last_day(add_months(get_first_day(getdate(day or today())), n))


def apply_credit(customer: str, company: str) -> float:
	"""Settle this Customer's open invoices from their advances: estate charges first
	(oldest first), then LAWMA. Returns the amount applied."""
	if credit(customer) <= 0:
		return 0.0
	from erpnext.accounts.party import get_party_account

	rec = frappe.get_doc("Payment Reconciliation")
	rec.company, rec.party_type, rec.party = company, "Customer", customer
	rec.receivable_payable_account = get_party_account("Customer", customer, company)
	rec.get_unreconciled_entries()
	if not rec.invoices or not rec.payments:
		return 0.0
	kinds = {
		name: kind
		for name, kind in frappe.db.sql(
			"select name, ifnull(charge_kind, '') from `tabSales Invoice` where name in %s", [[i.invoice_number for i in rec.invoices]]
		)
	}
	invoices = sorted(rec.invoices, key=lambda i: (kinds.get(i.invoice_number) == "LAWMA", str(i.get("posting_date") or ""), i.invoice_number))
	payments = [p for p in rec.payments if p.get("reference_type") == "Payment Entry"]
	if not payments:
		return 0.0
	before = credit(customer)
	rec.allocate_entries({"invoices": [i.as_dict() for i in invoices], "payments": [p.as_dict() for p in payments]})
	rec.reconcile()
	return before - credit(customer)
