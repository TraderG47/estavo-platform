"""Pre-due, overdue, suspended and restored notices (spec §2, §8). All of them are
automatic notifications: held back by the master switch, logged per channel, de-duplicated."""

import calendar

import frappe

from estate_ops import branding
from frappe.utils import add_days, add_months, flt, formatdate, get_first_day, getdate, today

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting, lawma_enabled
from estate_ops.utils import account_status as status_mod
from estate_ops.utils.address import unit_address
from estate_ops.billing import credit as credit_mod
from estate_ops.portal import paylink
from estate_ops.whatsapp import notify



def _excl(company) -> str:
	"""' (excluding LAWMA)' only while LAWMA exists at all; with LAWMA switched off the texts never mention it."""
	return " (excluding LAWMA)" if lawma_enabled(company) else ""


def run_daily():
	"""Scheduled daily (hooks.py), only for estates with billing enabled."""
	for company in frappe.get_all("Company", pluck="name"):
		if not int(get_setting(company, "billing_enabled") or 0):
			continue
		for job in (send_pre_due_reminders, send_overdue_reminders):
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
	"""Last week of the month, for what falls due on the 1st (the total, including LAWMA while LAWMA is on).
	* credit covers it: nothing is sent;
	* credit covers part of it: the credit-low notice goes INSTEAD of the pre-due one
	  (never both), with the shortfall;
	* no credit: the pre-due reminder.
	Both the Primary Resident and the Deputy are told."""
	day = getdate(day or today())
	if not pre_due_window(company, day):
		return 0
	next_first = add_months(get_first_day(day), 1)
	rows = frappe.db.sql(
		"""select customer, sum(outstanding_amount) amount from `tabSales Invoice`
		where company = %s and docstatus = 1 and is_return = 0 and outstanding_amount > 0 and due_date = %s
		and (%s or ifnull(charge_kind, '') != 'LAWMA') group by customer""",
		(company, next_first, 1 if lawma_enabled(company) else 0),
		as_dict=True,
	)
	sent = 0
	for row in rows:
		held, total = credit_mod.credit(row.customer), flt(row.amount)
		if held >= total and held > 0:  # their credit covers it: no reminder
			continue
		due, month = formatdate(next_first, "d MMM yyyy"), status_mod.month_label(day)
		for i, (contact, co) in enumerate(notify.billing_recipients(row.customer)):
			suffix = "" if i == 0 else f":{contact}"
			if held > 0:
				short = notify.money(total - held)
				result = notify.send(
					"credit_low", co, contact, [notify.money(held), notify.money(total), due, short], dual=True,
					button_params=[paylink.make_token(row.customer)],
					subject="Your account credit will not cover your charges",
					email_body=notify._html(
						f"Your account credit of {notify.money(held)} will not cover your charges of {notify.money(total)} due on {due}.",
						f"Please top up at least {short}: {paylink.pay_url(row.customer)}",
					),
					reference=("Customer", f"{row.customer}:credit:{day}{suffix}"), dedupe_days=1,
				)
			else:
				amount = notify.money(total)  # the total falling due
				result = notify.send(
					"pre_due_reminder", co, contact, [amount, month, due], dual=True, button_params=[paylink.make_token(row.customer)],
					subject=f"Payment due on {due}",
					email_body=notify._html(f"Your charges of {amount} for {month} fall due on {due}.", f"Please pay before the due date: {paylink.pay_url(row.customer)}"),
					reference=("Customer", f"{row.customer}:{day}{suffix}"), dedupe_days=1,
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
		address = unit_address(unit.name)
		months = "; ".join(f"{e['month']} {notify.money(e['amount'])}" for e in state["owed"])  # one line, "; " separated
		total, when = notify.money(state["total_owed"]), formatdate(state["suspends_on"], "d MMMM yyyy") if state["suspends_on"] else "soon"
		for i, (contact, co) in enumerate(notify.billing_recipients(unit.occupant)):
			result = notify.send(
				"overdue_notice", co, contact, [address, months, total, when], dual=True, button_params=[paylink.make_token(unit.occupant)],
				subject=f"Overdue estate charges for {address}",
				email_body=notify._html(
					f"The account for {address} has unpaid estate charges{_excl(company)}: {months}. Total owed: {total}.",
					f"If this is not paid by {when}, estate services for your household will be withdrawn, including all access codes.",
					f"Pay now: {paylink.pay_url(unit.occupant)}",
				),
				reference=("Unit", f"{unit.name}:{day}" + ("" if i == 0 else f":{contact}")), dedupe_days=1,
			)
			sent += "sent" in result.values()
	return sent


def send_suspended(unit, customer, state, required):
	address = unit_address(unit)
	need = notify.money(required)
	for i, (contact, co) in enumerate(notify.billing_recipients(customer)):
		# the first approved wording took the month count; version 2 does not (template_api)
		months = [str(state["months_owed"])] if notify.template_name(co, "account_suspended") == "estavo_account_suspended" else []
		notify.send(
			"account_suspended", co, contact, [address, *months, need], dual=True, button_params=[paylink.make_token(customer)],
			subject=f"Estate services on hold for {address}",
			email_body=notify._html(
				f"Estate services for {address} have been withdrawn because the account has {state['months_owed']} {'month' if state['months_owed'] == 1 else 'months'} of unpaid estate charges{_excl(frappe.db.get_value('Unit', unit, 'company'))}.",
				"All access codes for your household are cancelled and new ones cannot be created.",
				f"Paying at least {need} restores your services. Pay now: {paylink.pay_url(customer)}",
			),
			reference=("Unit", f"{unit}:suspended:{today()}" + ("" if i == 0 else f":{contact}")), dedupe_days=1,
		)


def send_restored(unit, customer, state):
	address, left = unit_address(unit), notify.money(state["total_owed"])
	for i, (contact, co) in enumerate(notify.billing_recipients(customer)):
		notify.send(
			"services_restored", co, contact, [address, left], dual=True, auto=False,  # follows a payment or a staff action
			subject=f"Estate services restored for {address}",
			email_body=notify._html(
				f"Estate services for {address} have been restored following your payment. The balance still owed is {left}.",
				"Access codes cancelled earlier are not restored, but you can create new ones.",
				f"Your account: {branding.portal_url()}/my-estate",
			),
			reference=("Unit", f"{unit}:restored:{today()}" + ("" if i == 0 else f":{contact}")), dedupe_days=1,
		)
