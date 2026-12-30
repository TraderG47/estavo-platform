"""Rent module R6b: reminders (rent spec 11), by e-mail until the rental WhatsApp templates are approved (Q12). The daily rent job calls `daily`.

* **Rent due**: before the due date at the client's days (monthly 3 and 1, the longer frequencies 14, 7 and 1) and on the due date, for an invoice still unpaid.
* **Overdue**: when the lease's grace days have passed, then every N days, up to a maximum.
* **Lease expiry**: monthly 14 and 7 days, the longer frequencies 90, 60 and 30 days before the end: the renter and the primary owner are told, and an Estate Administrator gets a task to decide on renewal.
Every renter reminder has a copy for the building's primary owner, worded for the owner. A reminder is sent once per threshold (the nearest that applies, so a late start does not send three at once)."""
import frappe
from frappe import _
from frappe.utils import add_days, flt, fmt_money, formatdate, getdate, today

from estate_ops.rentals import leases, messages, owners, schedule

DEFAULTS = {"rent_due_days_monthly": "3,1", "rent_due_days_longer": "14,7,1", "lease_expiry_days_monthly": "14,7", "lease_expiry_days_longer": "90,60,30"}


def enabled(company: str) -> bool:
	value = frappe.db.get_value("Estate Settings", company, "rent_reminders_enabled")
	return True if value is None else bool(int(value))


def days_setting(company: str, field: str) -> list:
	raw = frappe.db.get_value("Estate Settings", company, field) or DEFAULTS[field]
	return sorted({int(x) for x in str(raw).replace(" ", "").split(",") if x.isdigit()}, reverse=True)


def nearest(left: int, thresholds: list, sent: str):
	"""The nearest threshold that has come (smallest d with left <= d) if it has not been sent: (d, the new 'sent' string marking it and every larger one). Else None."""
	have = {int(x) for x in (sent or "").split(",") if x.isdigit()}
	due = [d for d in thresholds if 0 <= left <= d]
	if not due:
		return None
	d = min(due)
	if d in have:
		return None
	return d, ",".join(str(x) for x in sorted(have | {t for t in thresholds if t >= d}, reverse=True))


def _unit_name(lease) -> str:
	return frappe.db.get_value("Unit", lease.unit, "unit_name") or lease.unit


def _owner_email(lease):
	building = frappe.db.get_value("Unit", lease.unit, "building")
	owner = next((o["owner"] for o in owners.owners_of(building, today()) if o["role"] == "primary"), None) if building else None
	return owner and frappe.db.get_value("Customer", owner, "email_id")


def _mail(company, to, subject, body):
	try:
		if to:
			messages.send(company, recipients=[to], subject=subject, message="<p>" + frappe.utils.escape_html(body) + "</p>")
	except Exception:
		frappe.log_error(title="Rent reminder was not sent", message=subject)


def _both(lease, subject, renter_text, owner_text):
	"""The renter's reminder and the primary owner's copy (worded for the owner)."""
	_mail(lease.company, frappe.db.get_value("Customer", lease.billing_customer, "email_id"), subject, renter_text)
	_mail(lease.company, _owner_email(lease), subject, owner_text)


def _outstanding(row) -> float:
	return flt(frappe.db.get_value("Sales Invoice", row.invoice, "outstanding_amount")) if row.invoice else 0.0


def rent_due(company: str) -> int:
	sent = 0
	for row in frappe.get_all(schedule.ROW, filters={"company": company, "status": ["in", (schedule.INVOICED, schedule.PART)], "invoice": ["is", "set"]},
	                          fields=["name", "lease", "due_date", "invoice", "period_start", "reminded_days"]):
		left = (getdate(row.due_date) - getdate(today())).days
		lease = frappe.get_doc(leases.LEASE, row.lease)
		if lease.status not in leases.LIVE or left < 0 or _outstanding(row) <= 0:
			continue
		field = "rent_due_days_monthly" if lease.rent_frequency == "Monthly" else "rent_due_days_longer"
		hit = nearest(left, sorted(set(days_setting(company, field)) | {0}, reverse=True), row.reminded_days)
		if not hit:
			continue
		frappe.db.set_value(schedule.ROW, row.name, "reminded_days", hit[1], update_modified=False)
		unit, amount, when = _unit_name(lease), fmt_money(_outstanding(row), currency="NGN"), formatdate(row.due_date, "d MMM yyyy")
		how = _("today") if left == 0 else _("in {0} day(s)").format(left)
		_both(lease, _("Rent for {0} is due {1}").format(unit, how), _("Your rent of {0} for {1} is due on {2} ({3}).").format(amount, unit, when, how),
		      _("The rent of {0} for {1} is due on {2} ({3}) and is not yet paid.").format(amount, unit, when, how))
		sent += 1
	return sent


def overdue(company: str) -> int:
	sent, day = 0, getdate(today())
	every = int(frappe.db.get_value("Estate Settings", company, "rent_overdue_every_days") or 7)
	most = int(frappe.db.get_value("Estate Settings", company, "rent_overdue_max") or 4)
	for row in frappe.get_all(schedule.ROW, filters={"company": company, "status": ["in", (schedule.INVOICED, schedule.PART, schedule.OVERDUE)], "invoice": ["is", "set"]},
	                          fields=["name", "lease", "due_date", "invoice", "overdue_reminders", "last_overdue_reminder_on"]):
		lease = frappe.get_doc(leases.LEASE, row.lease)
		if lease.status not in leases.LIVE or _outstanding(row) <= 0:
			continue
		if day <= getdate(add_days(row.due_date, int(lease.grace_days or 0))) or int(row.overdue_reminders or 0) >= most:
			continue
		if row.last_overdue_reminder_on and (day - getdate(row.last_overdue_reminder_on)).days < every:
			continue
		frappe.db.set_value(schedule.ROW, row.name, {"overdue_reminders": int(row.overdue_reminders or 0) + 1, "last_overdue_reminder_on": day}, update_modified=False)
		unit, amount, when = _unit_name(lease), fmt_money(_outstanding(row), currency="NGN"), formatdate(row.due_date, "d MMM yyyy")
		_both(lease, _("Rent for {0} is overdue").format(unit), _("Your rent of {0} for {1} was due on {2} and is still unpaid. Please pay it, or contact the estate office.").format(amount, unit, when),
		      _("The rent of {0} for {1}, due on {2}, is overdue.").format(amount, unit, when))
		sent += 1
	return sent


def expiring(company: str) -> int:
	sent = 0
	for name in frappe.get_all(leases.LEASE, filters={"company": company, "status": ["in", leases.LIVE]}, pluck="name"):
		lease = frappe.get_doc(leases.LEASE, name)
		left = (getdate(lease.end_date) - getdate(today())).days
		field = "lease_expiry_days_monthly" if lease.rent_frequency == "Monthly" else "lease_expiry_days_longer"
		hit = nearest(left, days_setting(company, field), lease.get("expiry_reminded"))
		if not hit:
			continue
		first = not lease.get("expiry_reminded")
		frappe.db.set_value(leases.LEASE, name, "expiry_reminded", hit[1], update_modified=False)
		unit, when = _unit_name(lease), formatdate(lease.end_date, "d MMM yyyy")
		_both(lease, _("Your lease of {0} ends on {1}").format(unit, when), _("Your lease of {0} ends on {1}. Please speak to the estate office about renewing it.").format(unit, when),
		      _("The lease of {0} ends on {1}. The estate office will discuss renewal with the renter.").format(unit, when))
		if first:
			_task(lease, _("Decide on renewing the lease of {0} (ends {1})").format(unit, when))
		sent += 1
	return sent


def _task(lease, text: str):
	"""A task for each Estate Administrator to decide on renewal."""
	from estate_ops import roles

	for user in roles.users_with((roles.ADMIN,)):
		if user != "Administrator":
			frappe.get_doc({"doctype": "ToDo", "allocated_to": user, "description": text, "reference_type": leases.LEASE, "reference_name": lease.name, "priority": "Medium"}).insert(ignore_permissions=True)


def daily(company: str | None = None) -> dict:
	out = {"due": 0, "overdue": 0, "expiring": 0}
	for co in ([company] if company else frappe.get_all("Company", pluck="name")):
		if not enabled(co) or not owners.enabled(co) or messages.held(co):
			continue  # switched off, rentals off, or the master switch is off: nothing is sent and nothing is marked sent, so it all goes once it is on
		out["due"] += rent_due(co)
		out["overdue"] += overdue(co)
		out["expiring"] += expiring(co)
	return out
