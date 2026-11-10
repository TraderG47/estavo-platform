"""Payment allocation (spec §2): a payment made for specific invoices (e.g. through
an invoice's payment link) always settles those. An unallocated payment from a
Customer goes oldest-first to estate charges, and only then to LAWMA."""

import frappe
from frappe.utils import flt


def auto_allocate(doc, method=None):
	if doc.party_type != "Customer" or doc.payment_type != "Receive" or doc.get("references") or not doc.is_new() or doc.flags.get("skip_auto_allocate"):
		return
	remaining = flt(doc.paid_amount)
	if remaining <= 0:
		return
	invoices = frappe.db.sql(
		"""
		select name, due_date, grand_total, outstanding_amount from `tabSales Invoice`
		where customer = %s and docstatus = 1 and is_return = 0 and outstanding_amount > 0 and company = %s
		order by (ifnull(charge_kind, '') = 'LAWMA'), due_date, posting_date, name
		""",
		(doc.party, doc.company),
		as_dict=True,
	)
	for inv in invoices:
		if remaining <= 0:
			break
		amount = min(remaining, flt(inv.outstanding_amount))
		doc.append(
			"references",
			{
				"reference_doctype": "Sales Invoice", "reference_name": inv.name, "due_date": inv.due_date,
				"total_amount": inv.grand_total, "outstanding_amount": inv.outstanding_amount, "allocated_amount": amount,
			},
		)
		remaining -= amount
