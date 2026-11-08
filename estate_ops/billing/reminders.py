"""Pre-due, overdue, suspended and restored notices (spec §2, §8). All of them are
automatic notifications: held back by the master switch, logged per channel, de-duplicated."""

import calendar

import frappe
from frappe.utils import add_days, add_months, flt, formatdate, get_first_day, getdate, today

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting
from estate_ops.utils import account_status as status_mod
from estate_ops.utils.address import unit_address
from estate_ops.billing import credit as credit_mod
from estate_ops.portal import paylink
from estate_ops.whatsapp import notify

PORTAL = notify.PORTAL


def run_daily():
	"""Scheduled daily (hooks.py), only for estates with billing enabled."""
	for company in frappe.get_all("Company", pluck="name"):
		if not int(get_setting(company, "billing_enabled") or 0):
			continue
		for job in (send_pre_due_reminders, send_credit_low_reminders, send_overdue_reminders):
			try:
				job(company)
			except Exception:
				frappe.log_error(title=f"{job.__name__} failed", message=company)
		frappe.db.commit()


def pre_due_window(company, day=None):
	"""True on the first day of the month's last `pre_due_reminder_days`, and on the last day (the day before the 1st)."""
	day = getdate(day or today())
	last = day.replace(day=calendar.monthrange(day.year, day.month)[1])
	span = int(get_setting(company, "pre_due_reminder_days") or 7)
	return day == add_days(last, -(span - 1)) or day == last


def overdue_day(company, day=None):
	day = getdate(day or today())
	last = day.replace(day=calendar.monthrange(day.year, day.month)[1])
	span = int(get_setting(company, "pre_due_reminder_days") or 7)
	days = {int(x) for x in str(get_setting(company, "overdue_reminder_days") or "1,15").replace(" ", "").split(",") if x.isdigit()}
	return day.day in days or day == add_days(last, -(span - 1))


def send_pre_due_reminders(company, day=None):
	"""Last week of the month: accounts whose credit won't cover what falls due on the 1st."""
	day = getdate(day or today())
	if not pre_due_window(company, day):
		return 0
	next_first = add_months(get_first_day(day), 1)
	rows = frappe.db.sql(
		"""select customer, sum(outstanding_amount) amount from `tabSales Invoice`
		where company = %s and docstatus = 1 and is_return = 0 and outstanding_amount > 0 and due_date = %s group by customer""",
		(company, next_first),
		as_dict=True,
	)
	sent = 0
	for row in rows:
		needed = flt(row.amount) - credit_mod.credit(row.customer)
		if needed <= 0:  # their credit covers it: no reminder
			continue
		contact, co = notify.customer_recipient(row.customer)
		if not contact:
			continue
		# What is still needed after any credit: the total falling due, LAWMA included.
		amount, month, due = notify.money(needed), status_mod.month_label(day), formatdate(next_first, "d MMM yyyy")
		result = notify.send(
			"pre_due_reminder", co, contact, [amount, month, due], dual=True, button_params=[paylink.make_token(row.customer)],
			subject=f"Payment due on {due}",
			email_body=notify._html(f"Your charges of {amount} for {month} fall due on {due}.", f"Please pay before the due date: {paylink.pay_url(row.customer)}"),
			reference=("Customer", f"{row.customer}:{day}"), dedupe_days=1,
		)
		sent += "sent" in result.values()
	return sent


def send_credit_low_reminders(company, day=None):
	"""Last week of the month: a resident holding credit that will no longer cover next
	month's charges is told, with what they still need."""
	day = getdate(day or today())
	if not pre_due_window(company, day):
		return 0
	next_first = add_months(get_first_day(day), 1)
	customers = frappe.db.sql_list(
		"""select distinct party from `tabPayment Entry` where company = %s and docstatus = 1 and party_type = 'Customer'
		and payment_type = 'Receive' and unallocated_amount > 0""",
		company,
	)
	sent = 0
	for customer in customers:
		held, monthly = credit_mod.credit(customer), credit_mod.monthly_total(customer)
		if held <= 0 or monthly <= 0 or held >= monthly:
			continue
		contact, co = notify.customer_recipient(customer)
		if not contact:
			continue
		month = formatdate(next_first, "MMMM yyyy")
		short = notify.money(monthly - held)
		result = notify.send(
			"credit_low", co, contact, [notify.money(held), notify.money(monthly), month, short], dual=True,
			button_params=[paylink.make_token(customer)],
			subject="Your credit is about to run out",
			email_body=notify._html(
				f"Your credit of {notify.money(held)} will not cover your charges of {notify.money(monthly)} for {month}, which are invoiced on the 1st.",
				f"Please add at least {short}: {paylink.pay_url(customer)}",
			),
			reference=("Customer", f"{customer}:credit:{day}"), dedupe_days=1,
		)
		sent += "sent" in result.values()
	return sent


def send_overdue_reminders(company, day=None):
	"""Accounts in GRACE: the months owed, what will be withdrawn, and the date."""
	day = getdate(day or today())
	if not overdue_day(company, day):
		return 0
	sent = 0
	for unit in frappe.get_all("Unit", filters={"company": company, "occupant": ["is", "set"]}, fields=["name", "occupant"]):
		state = status_mod.get_customer_account_status(unit.occupant, unit.name)
		if state["status"] != "Grace" or not state["owed"]:
			continue
		contact, co = notify.customer_recipient(unit.occupant)
		if not contact:
			continue
		address = unit_address(unit.name)
		months = "; ".join(f"{e['month']} {notify.money(e['amount'])}" for e in state["owed"])  # one line, "; " separated
		total, when = notify.money(state["total_owed"]), formatdate(state["suspends_on"], "d MMMM yyyy") if state["suspends_on"] else "soon"
		result = notify.send(
			"overdue_notice", co, contact, [address, months, total, when], dual=True, button_params=[paylink.make_token(unit.occupant)],
			subject=f"Overdue estate charges for {address}",
			email_body=notify._html(
				f"The account for {address} has unpaid estate charges (excluding LAWMA): {months}. Total owed: {total}.",
				f"If this is not paid by {when}, estate services for your household will be withdrawn, including all access codes.",
				f"Pay now: {paylink.pay_url(unit.occupant)}",
			),
			reference=("Unit", f"{unit.name}:{day}"), dedupe_days=1,
		)
		sent += "sent" in result.values()
	return sent


def send_suspended(unit, customer, state, required):
	contact, co = notify.customer_recipient(customer)
	if not contact:
		return
	address = unit_address(unit)
	need = notify.money(required)
	notify.send(
		"account_suspended", co, contact, [address, str(state["months_owed"]), need], dual=True, button_params=[paylink.make_token(customer)],
		subject=f"Estate services on hold for {address}",
		email_body=notify._html(
			f"Estate services for {address} have been withdrawn because the account has {state['months_owed']} months of unpaid estate charges (excluding LAWMA).",
			"All access codes for your household are cancelled and new ones cannot be created.",
			f"Paying at least {need} restores your services. Pay now: {paylink.pay_url(customer)}",
		),
		reference=("Unit", f"{unit}:suspended:{today()}"), dedupe_days=1,
	)


def send_restored(unit, customer, state):
	contact, co = notify.customer_recipient(customer)
	if not contact:
		return
	address, left = unit_address(unit), notify.money(state["total_owed"])
	notify.send(
		"services_restored", co, contact, [address, left], dual=True,
		subject=f"Estate services restored for {address}",
		email_body=notify._html(
			f"Estate services for {address} have been restored following your payment. The balance still owed is {left}.",
			"Access codes cancelled earlier are not restored, but you can create new ones.",
			f"Your account: {PORTAL}/my-estate",
		),
		reference=("Unit", f"{unit}:restored:{today()}"), dedupe_days=1,
	)
