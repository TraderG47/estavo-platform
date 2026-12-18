"""The monthly Technology Service Fee statement (spec 9.3): every fee settled in the month, by which payment.

Fees settled through the gateway were already taken by Paystack's split; fees settled by payments outside it (cash,
transfers recorded by staff) are owed by the estate to Flexsource. The summary shows both."""

import frappe
from frappe.utils import add_months, flt, get_first_day, get_last_day, getdate, today

from estate_ops import tech_fee


def execute(filters=None):
	filters = frappe._dict(filters or {})
	start = get_first_day(filters.get("month") or today())
	end = get_last_day(start)
	columns = [
		{"fieldname": "posting_date", "label": "Date", "fieldtype": "Date", "width": 100},
		{"fieldname": "payment_entry", "label": "Payment", "fieldtype": "Link", "options": "Payment Entry", "width": 170},
		{"fieldname": "invoice", "label": "Invoice", "fieldtype": "Link", "options": "Sales Invoice", "width": 170},
		{"fieldname": "customer", "label": "Customer", "fieldtype": "Link", "options": "Customer", "width": 180},
		{"fieldname": "channel", "label": "Paid through", "fieldtype": "Data", "width": 120},
		{"fieldname": "collected", "label": "Collected by the split", "fieldtype": "Currency", "width": 150},
		{"fieldname": "owed", "label": "Owed to Flexsource", "fieldtype": "Currency", "width": 150},
	]
	invoices = frappe.db.sql("""select distinct si.name, si.customer from `tabSales Invoice` si
		join `tabPayment Entry Reference` ref on ref.reference_name = si.name and ref.reference_doctype = 'Sales Invoice'
		join `tabPayment Entry` pe on pe.name = ref.parent and pe.docstatus = 1 and pe.posting_date between %s and %s
		where si.docstatus = 1 and si.estavo_tech_fee > 0""" + (" and si.company = %s" if filters.get("company") else ""),
		(start, end, filters.company) if filters.get("company") else (start, end), as_dict=True)
	data = []
	for inv in invoices:
		for part in tech_fee.fee_by_payment(inv.name):
			if not (start <= getdate(part["posting_date"]) <= end):
				continue
			data.append({"posting_date": part["posting_date"], "payment_entry": part["payment_entry"], "invoice": inv.name,
				"customer": inv.customer, "channel": "Gateway" if part["gateway"] else "Outside the gateway",
				"collected": part["fee"] if part["gateway"] else 0, "owed": 0 if part["gateway"] else part["fee"]})
	data.sort(key=lambda r: (r["posting_date"], r["payment_entry"]))
	owed = flt(sum(r["owed"] for r in data), 2)
	summary = [
		{"label": "Collected by the split", "value": flt(sum(r["collected"] for r in data), 2), "datatype": "Currency"},
		{"label": f"Owed to Flexsource for {start:%B %Y}", "value": owed, "datatype": "Currency", "indicator": "Red" if owed else "Green"},
	]
	return columns, data, None, None, summary


def previous_month():
	return get_first_day(add_months(today(), -1))
