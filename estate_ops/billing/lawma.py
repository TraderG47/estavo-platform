"""The monthly LAWMA process (spec §2). LAWMA is billed monthly, post-paid, due on the 1st
of the following month, on its own invoice, and never affects estate status.

Daily at 08:00:
* the 1st: record every LAWMA defaulter (unpaid LAWMA invoice already due) and email the
  Estate Administrator(s) of that estate the list;
* days 1..N (`lawma_reminder_days`, 7): one reminder a day to each defaulter's Primary Resident;
* days 2..N: a short email to the Estate Administrator(s) when defaulters have paid since the last one;
* day N+1: the final list of units still unpaid.
The system never contacts LAWMA. All of it needs billing enabled and the master switch on."""

import frappe
from frappe.utils import flt, formatdate, getdate, today

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting, lawma_enabled
from estate_ops.utils import account_status as status_mod
from estate_ops.utils.address import unit_address
from estate_ops.portal import paylink
from estate_ops.whatsapp import notify

DOCTYPE = "LAWMA Defaulter"


def run_daily(day=None):
	day = getdate(day or today())
	for company in frappe.get_all("Company", pluck="name"):
		if not int(get_setting(company, "billing_enabled") or 0) or not lawma_enabled(company):
			continue  # billing off, or LAWMA switched off: no defaulter list, reminder, update or final list
		try:
			process_company(company, day)
		except Exception:
			frappe.log_error(title="LAWMA process failed", message=company)
		frappe.db.commit()


def estate_managers(company, roles=("Estate Administrator", "Estate President")):
	"""Emails of the enabled Estate Administrators of this estate: those scoped to the Company,
	else (single-estate sites) the unscoped ones."""
	users = frappe.db.sql(
		"""select distinct u.name, u.email, u.estate_company from tabUser u join `tabHas Role` hr on hr.parent = u.name
		where hr.role in %(roles)s and u.enabled = 1 and u.user_type = 'System User'""",
		{"roles": tuple(roles)}, as_dict=True,
	)
	scoped = [u for u in users if u.estate_company == company or frappe.db.exists("User Permission", {"user": u.name, "allow": "Company", "for_value": company})]
	chosen = scoped or [u for u in users if not u.estate_company and not frappe.db.exists("User Permission", {"user": u.name, "allow": "Company"})]
	return [u.email or u.name for u in chosen]


def record_defaulters(company, day):
	"""A LAWMA defaulter is a unit with a LAWMA invoice still unpaid on its due date."""
	new = []
	for inv in frappe.db.sql(
		"""select name, customer, unit, due_date, billing_month, outstanding_amount from `tabSales Invoice`
		where company = %s and docstatus = 1 and is_return = 0 and charge_kind = 'LAWMA' and outstanding_amount > 0 and due_date <= %s""",
		(company, day),
		as_dict=True,
	):
		if frappe.db.exists(DOCTYPE, {"invoice": inv.name}):
			continue
		doc = frappe.get_doc(
			{
				"doctype": DOCTYPE, "company": company, "unit": inv.unit, "address": unit_address(inv.unit) if inv.unit else "", "customer": inv.customer,
				"invoice": inv.name, "month": status_mod.month_label(inv.billing_month or inv.due_date), "amount": inv.outstanding_amount, "listed_on": day,
			}
		).insert(ignore_permissions=True)
		new.append(doc)
	return new


def refresh_payments(company, day):
	"""Mark defaulters whose invoice has since been paid."""
	for rec in frappe.get_all(DOCTYPE, filters={"company": company, "paid_on": ["is", "not set"]}, fields=["name", "invoice"]):
		outstanding = frappe.db.get_value("Sales Invoice", rec.invoice, "outstanding_amount")
		if outstanding is not None and flt(outstanding) <= 0:
			frappe.db.set_value(DOCTYPE, rec.name, "paid_on", day)


def unpaid(company):
	return frappe.get_all(DOCTYPE, filters={"company": company, "paid_on": ["is", "not set"]}, fields=["*"], order_by="address")


def _table(rows):
	if not rows:
		return "<p>None.</p>"
	head = "<tr><th>Unit</th><th>Month</th><th>Amount</th><th>Billed party</th></tr>"
	body = "".join(f"<tr><td>{frappe.utils.escape_html(r.address or r.unit)}</td><td>{r.month}</td><td>{notify.money(r.amount)}</td><td>{frappe.utils.escape_html(r.customer)}</td></tr>" for r in rows)
	total = sum(flt(r.amount) for r in rows)
	return f"<table border='1' cellpadding='4' style='border-collapse:collapse'>{head}{body}</table><p>Total: {notify.money(total)}</p>"


def process_company(company, day):
	window = int(get_setting(company, "lawma_reminder_days") or 7)
	managers = estate_managers(company)
	if day.day == 1:
		record_defaulters(company, day)
	refresh_payments(company, day)
	rows = unpaid(company)
	if day.day == 1:
		notify.send_staff_email(
			"lawma_list", company, managers, f"LAWMA defaulters for {status_mod.month_label(day)}",
			"<p>Units whose LAWMA fee was unpaid on its due date. Please settle the estate's LAWMA bill and inform LAWMA's operators. The system does not contact LAWMA.</p>" + _table(rows),
			reference=("Company", f"{company}:{day}"),
		)
	if 1 <= day.day <= window:
		for rec in rows:
			remind(company, rec, day)
	if 2 <= day.day <= window:
		paid = frappe.get_all(DOCTYPE, filters={"company": company, "paid_on": ["is", "set"], "reported_paid_on": ["is", "not set"]}, fields=["*"])
		if paid:
			notify.send_staff_email(
				"lawma_paid", company, managers, "LAWMA defaulters who have paid",
				"<p>These units have paid since the last list and can be reinstated with LAWMA.</p>" + _table(paid), reference=("Company", f"{company}:{day}:paid"),
			)
			for rec in paid:
				frappe.db.set_value(DOCTYPE, rec.name, "reported_paid_on", day)
	if day.day == window + 1:
		notify.send_staff_email(
			"lawma_final", company, managers, f"Final LAWMA defaulters list for {status_mod.month_label(day)}",
			"<p>Units still unpaid.</p>" + _table(rows), reference=("Company", f"{company}:{day}:final"),
		)


def remind(company, rec, day):
	amount = notify.money(rec.amount)
	delivered = False
	for i, (contact, co) in enumerate(notify.billing_recipients(rec.customer)):
		result = notify.send(
			"lawma_reminder", co, contact, [rec.month, amount], dual=True, button_params=[paylink.make_token(rec.customer)],
			subject=f"LAWMA fee for {rec.month} is unpaid",
			email_body=notify._html(
				f"Your LAWMA fee for {rec.month} ({amount}) is unpaid. Please pay now, or LAWMA will not collect your waste this month.",
				f"Pay now: {paylink.pay_url(rec.customer)}",
			),
			reference=(DOCTYPE, f"{rec.name}:{day}" + ("" if i == 0 else f":{contact}")), dedupe_days=1,
		)
		delivered = delivered or "sent" in result.values()
	if delivered:
		frappe.db.set_value(DOCTYPE, rec.name, {"reminders_sent": (rec.reminders_sent or 0) + 1, "last_reminder_on": day})
