"""Suspension and reactivation (spec §2).

* The job on the 1st (after billing) opens a Unit Suspension for every unit that owes
  `late_after_months` months: all its active access codes are cancelled ("Account on
  hold") and the Primary Resident is told. Cancelled codes are never restored.
* Reactivation is automatic once payments since the suspension reach
  `reactivation_min_percent` of what was owed at that moment (LAWMA excluded). There is
  no late fee, and billing never pauses while suspended.
* `evaluate_unit` is also run when a payment is submitted and daily, and as a safety net
  when a code is requested or checked.
"""

import frappe
from frappe.utils import flt, today

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting
from estate_ops.utils import account_status as status_mod
from estate_ops.utils.address import unit_address

CANCEL_REASON = "Account on hold"


def run_monthly_check():
	"""Scheduled on the 1st (hooks.py)."""
	try:  # first record any payment Squad is still holding, so nobody is judged on a payment we have not recorded yet
		from estate_ops.payments.jobs import reconcile_before_suspension

		reconcile_before_suspension()
	except Exception:
		frappe.log_error(title="Missed-payment check before the suspension run failed")
	for company in frappe.get_all("Company", pluck="name"):
		if int(get_setting(company, "billing_enabled") or 0):
			check_company(company)


def run_daily_recovery():
	"""Scheduled daily: restores units whose payments have reached the threshold."""
	for rec in frappe.get_all("Unit Suspension", filters={"status": "Active"}, fields=["unit"]):
		company = frappe.db.get_value("Unit", rec.unit, "company")
		if int(get_setting(company, "billing_enabled") or 0):
			evaluate_unit(rec.unit)


def check_company(company):
	for unit in frappe.get_all("Unit", filters={"company": company, "occupant": ["is", "set"]}, pluck="name"):
		try:
			evaluate_unit(unit)
		except Exception:
			frappe.log_error(title="Suspension check failed", message=unit)
	frappe.db.commit()


def on_payment(doc, method=None):
	"""Payment Entry submit/cancel: re-evaluate the units the Customer is suspended in."""
	if doc.party_type != "Customer":
		return
	for unit in frappe.get_all("Unit Suspension", filters={"customer": doc.party, "status": "Active"}, pluck="unit"):
		evaluate_unit(unit)


def evaluate_unit(unit: str) -> str:
	"""Open or close this unit's suspension as the ledger says. Returns "suspended", "restored" or ""."""
	customer = frappe.db.get_value("Unit", unit, "occupant")
	if not customer:
		return ""
	if frappe.db.get_value("Customer", customer, "estate_status_override"):
		return ""  # an Estate Administrator's override decides; no automatic record
	current = status_mod.open_suspension(unit)
	if current:
		if status_mod.recovered(current, customer, unit):
			return _restore(unit, customer, current)
		return ""
	state = status_mod.get_customer_account_status(customer, unit)
	if state["status"] == "Suspended":
		return _suspend(unit, customer, state)
	return ""


def _suspend(unit, customer, state) -> str:
	from estate_ops.access.service import cancel_unit_codes

	company = frappe.db.get_value("Unit", unit, "company")
	pct = flt(get_setting(company, "reactivation_min_percent") or 50)
	balance = flt(state["total_owed"])
	cancelled = cancel_unit_codes(unit, CANCEL_REASON)
	rec = frappe.get_doc(
		{
			"doctype": "Unit Suspension", "unit": unit, "customer": customer, "status": "Active", "suspended_on": today(),
			"balance_at_suspension": balance, "required_payment": round(balance * pct / 100, 2), "codes_cancelled": cancelled,
		}
	).insert(ignore_permissions=True)
	from estate_ops.billing import reminders

	reminders.send_suspended(unit, customer, state, rec.required_payment)
	frappe.db.set_value("Unit Suspension", rec.name, "notified_on", today())
	return "suspended"


def _restore(unit, customer, rec) -> str:
	frappe.db.set_value("Unit Suspension", rec.name, {"status": "Restored", "restored_on": today()})
	from estate_ops.billing import reminders

	state = status_mod.get_customer_account_status(customer, unit)
	reminders.send_restored(unit, customer, state)
	return "restored"
