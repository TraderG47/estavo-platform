"""Counting the units a client is billed on (licence wallet spec 2a), on the site.

The count follows the licence's `billable_unit_rule` (occupied units, or every declared unit); the licensed number is the floor, never a
ceiling: ESTAVO never refuses a unit. Each month keeps the count on the 1st and the peak. Both go to estavo-hooks, which debits the
1st's month from the licence credit and bills any units above it at month end (`billing.month_end_extra`). The first time the count
goes above the licence, the client's Finance Office and President and the Master are told once."""

import json

import frappe
from frappe.utils import add_months, get_first_day, getdate, now_datetime, today

from estate_ops.licensing import api, billing

DT = "Unit Count Month"


def terms() -> tuple:
	"""(plan, terms) of this site's licence; (None, None) when it has none (a licence from before plans)."""
	found = api.payload() or {}
	return found.get("plan"), found.get("terms")


def count_units(rule: str = "occupied_with_floor") -> int:
	"""The units to bill on now: occupied units, or all declared ones when the licence says so."""
	filters = {} if rule == "all_declared" else {"status": "Occupied"}
	return frappe.db.count("Unit", filters)


def period_of(day=None) -> str:
	return getdate(day or today()).strftime("%Y-%m")


def _row(period: str, create_with: dict | None = None):
	name = frappe.db.get_value(DT, {"period": period}, "name")
	if name or create_with is None:
		return name
	doc = frappe.get_doc({"doctype": DT, "period": period, **create_with})
	doc.flags.ignore_permissions = True
	doc.insert()
	return doc.name


def record(day=None) -> dict | None:
	"""Update this month's row from the units as they are now: the peak only ever rises; the count on the 1st is set once (on the 1st, or
	when the month's row is first made). Runs daily and whenever a unit is added or changes status."""
	plan, t = terms()
	if not t:
		return None
	count = count_units(t.get("billable_unit_rule", "occupied_with_floor"))
	period = period_of(day)
	frappe.flags.in_units_job = True
	try:
		name = _row(period, {"count_on_first": count, "peak": count, "licensed_units": int(t["licensed_units"])})
		row = frappe.get_doc(DT, name)
		changed = False
		if count > (row.peak or 0):
			row.peak, changed = count, True
		if int(t["licensed_units"]) != row.licensed_units:
			row.licensed_units, changed = int(t["licensed_units"]), True
		if changed:
			row.flags.ignore_permissions = True
			row.save()
		notify_if_over(row, count)
	finally:
		frappe.flags.in_units_job = False
	return {"period": period, "count": count, "peak": row.peak, "count_on_first": row.count_on_first, "licensed_units": row.licensed_units}


def notify_if_over(row, count: int):
	"""Once, the first time the units go above the licensed number: the client's Finance Office and President and the Master are told."""
	if count <= int(row.licensed_units or 0) or row.notified_on or _ever_notified():
		return
	from estate_ops import master
	from estate_ops.licensing import enforce

	frappe.db.set_value(DT, row.name, "notified_on", today())
	body = (f"You now have {count} units; your licence covers {row.licensed_units}. Billing follows {count} units from {today()}. "
	        "No unit is ever refused; ask Flexsource to update your licence if the new number is permanent.")
	master.log_action("Licensed units exceeded", target=str(count), reason=body, details=json.dumps({"licensed": row.licensed_units, "count": count}))
	if enforce.notices_stopped():
		return
	recipients = sorted({u for role in ("Finance Office", "Estate President") for u in frappe.get_all("Has Role", filters={"role": role, "parenttype": "User"}, pluck="parent")
	                     if u not in ("Administrator", "Guest")})
	emails = [e for e in (frappe.db.get_value("User", u, "email") for u in recipients) if e and not e.endswith(".example")]
	if emails:
		from estate_ops import mailsetup

		frappe.sendmail(recipients=emails, sender=mailsetup.sender("billing"), subject="Your licensed units have been exceeded", message=body)


def _ever_notified() -> bool:
	"""A client is told the first time only, not every month it stays above."""
	return bool(frappe.db.exists(DT, {"notified_on": ["is", "set"]}))


def above_licence_months(upto=None) -> int:
	"""How many months in a row, up to the latest, the peak was above the licensed number: the console flags a client at 2 (spec 2a)."""
	n = 0
	for row in frappe.get_all(DT, fields=["peak", "licensed_units"], order_by="period desc", limit=12):
		if (row.peak or 0) > (row.licensed_units or 0):
			n += 1
		else:
			break
	return n


def report(period: str | None = None) -> dict | None:
	"""What estavo-hooks needs for a month's billing."""
	period = period or period_of()
	row = frappe.db.get_value(DT, {"period": period}, ["count_on_first", "peak", "licensed_units"], as_dict=True)
	if not row:
		return None
	return {"period": period, "count_on_first": row.count_on_first, "peak": row.peak, "licensed_units": row.licensed_units,
	        "above_licence_months": above_licence_months()}


def send_report(period: str | None = None):
	"""Tell estavo-hooks this month's counts. Quiet if hooks is down: the next run sends them again."""
	from estate_ops.payments import hooks_client

	data = report(period)
	if not data:
		return None
	try:
		hooks_client.call("POST", "/v1/units", data)
	except hooks_client.HooksError:
		frappe.log_error(title="Unit counts could not be reported to estavo-hooks")
		return None
	frappe.db.set_value(DT, {"period": data["period"]}, "reported_on", now_datetime())
	return data


def daily():
	"""00:10-ish every day: refresh the month's counts and report them (on the 1st this sets the count the month is billed on)."""
	if record():
		send_report()


def on_unit_change(doc, method=None):
	"""A unit was added or its status changed: the peak may have risen. Cheap when it has not."""
	if frappe.flags.in_install or frappe.flags.in_migrate or frappe.flags.in_patch:
		return
	try:
		record()
	except Exception:
		frappe.log_error(title="Unit count could not be updated")
