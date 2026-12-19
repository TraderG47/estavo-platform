"""A week before units are due to be suspended: tell the estate office which of them have a Primary
Resident who has not opted in to WhatsApp, so they can call or visit first. A staff alert.

Suspension happens on the 1st (billing/suspension.py), so this looks at what will be overdue then.
With a one-month threshold there is no Grace state beforehand, hence the look ahead."""

import frappe
from frappe.utils import add_months, date_diff, escape_html, formatdate, get_first_day, getdate, today

from estate_ops.billing import lawma
from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting
from estate_ops.utils import account_status as status_mod
from estate_ops.utils.address import unit_address
from estate_ops.utils.money import naira
from estate_ops.whatsapp import notify, optin

KEY = "presuspension_list"
DAYS_AHEAD = 7
ROLES = ("Estate Office", "Estate Administrator", "Estate President")


def run_daily():
	for company in frappe.get_all("Company", pluck="name"):
		if int(get_setting(company, "billing_enabled") or 0):
			try:
				send_list(company)
			except Exception:
				frappe.log_error(title="Pre-suspension list failed", message=company)
	frappe.db.commit()


def due_units(company, day=None) -> list:
	"""Units that will be suspended on the next 1st if nothing more is paid, and whose Primary Resident has not opted in."""
	day = getdate(day or today())
	on = getdate(add_months(get_first_day(day), 1))
	late_after = int(get_setting(company, "late_after_months") or 3)
	out = []
	for unit in frappe.get_all("Unit", filters={"company": company, "occupant": ["is", "set"]}, fields=["name", "occupant"], order_by="name"):
		if frappe.db.get_value("Customer", unit.occupant, "estate_status_override") or status_mod.open_suspension(unit.name):
			continue
		owed = status_mod.owed_invoices(unit.occupant, unit.name, as_of=on)
		if len({get_first_day(r.due_date) for r in owed}) < late_after:
			continue
		contact = frappe.db.get_value("Unit Occupant", {"parent": unit.name, "parenttype": "Unit", "customer": unit.occupant, "is_primary": 1, "active_to": ["is", "not set"]}, "contact")
		if not contact or optin.is_opted_in(contact):
			continue
		email = frappe.db.get_value("Contact", contact, "email_id")
		out.append(frappe._dict(
			unit=unit.name, address=unit_address(unit.name), name=frappe.db.get_value("Contact", contact, "full_name"),
			amount=sum(r.outstanding for r in owed), email="Yes" if notify._real_email(email) else "No", on=on,
		))
	return out


def send_list(company, day=None) -> int:
	"""Sent once per unit and suspension date. Returns how many units were listed."""
	day = getdate(day or today())
	if not 0 < date_diff(add_months(get_first_day(day), 1), day) <= DAYS_AHEAD:
		return 0
	rows = [r for r in due_units(company, day) if not frappe.db.exists(
		"Estate Notification Log", {"template_key": KEY, "reference_name": f"{r.unit}:{r.on}", "status": "Sent"})]
	if not rows:
		return 0
	body = "".join(
		f"<tr><td>{escape_html(r.name or '')}</td><td>{escape_html(r.address)}</td><td>{naira(r.amount)}</td><td>{r.email}</td></tr>" for r in rows)
	when = formatdate(rows[0].on, "d MMMM yyyy")
	result = notify.send_staff_email(
		KEY, company, lawma.estate_managers(company, ROLES), f"Due for suspension on {when}: residents not on WhatsApp",
		f"<p>These units are due to be suspended on {when}, and the Primary Resident has not opted in. Please call or visit them first.</p>"
		f"<table border='1' cellpadding='4' style='border-collapse:collapse'><tr><th>Name</th><th>Unit</th><th>Amount owed</th><th>Email on record</th></tr>{body}</table>",
		reference=("Company", f"{company}:{rows[0].on}"), alert=True,
	)
	if result != "sent":
		return 0
	for r in rows:
		notify._log(KEY, "Sent", "Email", ("Unit", f"{r.unit}:{r.on}"), None)
	return len(rows)
