"""The "Resident lifecycle" switches in Estate Settings (move-in/out addendum §9).

Every action, job, page and command asks this module; nothing else reads the fields.
Values are read each time, so a change takes effect at once, with no restart."""

import frappe
from frappe import _

OFF_MESSAGE = "This process is switched off in Estate Settings."

# field -> value an estate starts with. The later-phase processes start OFF (decided 5 Dec 2026).
SWITCHES = {
	"enable_two_step_moveout": 1,
	"enable_landlord_clearance": 0,
	"enable_clearance_override": 0,
	"enable_tenant_debt_transfer": 0,
	"enable_credit_refund": 0,
	"enable_exit_form": 1,
	"exit_form_email_all_staff": 1,
	"enable_gate_exit_check": 1,
	"enable_access_hold": 1,
	"stop_access_billing_on_hold": 1,
	"enable_short_let": 0,
	"enable_arrival_grace": 1,
	"enable_landlord_portal": 0,
	"enable_ownership_change": 0,
}
VALUES = {"landlord_reminder_max": 5, "refund_due_working_days": 10, "ownership_change_window_days": 90}
# Not built yet: they cannot be switched on.
NOT_BUILT = ()
# switch -> the switches it needs on
NEEDS = {
	"enable_landlord_clearance": ("enable_two_step_moveout", "enable_landlord_portal"),
	"enable_clearance_override": ("enable_two_step_moveout", "enable_landlord_clearance"),
	"enable_ownership_change": ("enable_landlord_portal",),
	"exit_form_email_all_staff": ("enable_exit_form",),
	"enable_gate_exit_check": ("enable_exit_form",),
	"stop_access_billing_on_hold": ("enable_access_hold",),
}
# switch -> the service it is (8.1, 8.3)
SERVICE_SWITCHES = {"enable_short_let": "short_let", "enable_ownership_change": "ownership_change"}
ROLE_TABLE = "exit_form_email_roles"
DEFAULT_EXIT_ROLES = ("Estate President", "Estate Administrator", "Finance Office", "Estate Office", "System Manager")
# Never emailed the exit form, and refused in the role list: auditors (no phone numbers), service accounts, gate guards.
EXCLUDED_ROLES = ("Auditor", "Payment Gateway Service", "Security Gate", "Customer", "Guest", "All", "Desk User")
AUDITED = tuple(SWITCHES) + tuple(VALUES)


def is_enabled(company: str | None, switch: str) -> bool:
	if switch not in SWITCHES:
		raise KeyError(switch)
	if switch in SERVICE_SWITCHES:  # a switch that is a service (8.1): never on without the Master's grant
		from estate_ops import services

		if not services.entitled(SERVICE_SWITCHES[switch]):
			return False
	value = frappe.db.get_value("Estate Settings", company, switch) if company else None
	return bool(int(SWITCHES[switch] if value in (None, "") else value))


def require(company: str | None, switch: str):
	if not is_enabled(company, switch):
		frappe.throw(_(OFF_MESSAGE))


def value(company: str | None, field: str) -> int:
	stored = frappe.db.get_value("Estate Settings", company, field) if company else None
	return int(VALUES[field] if stored in (None, "") else stored)


def exit_form_roles(company: str) -> list:
	"""Whose logins are emailed the exit form. With "email all staff" off: Estate Administrator and Estate President only."""
	if not is_enabled(company, "exit_form_email_all_staff"):
		return ["Estate Administrator", "Estate President"]
	if not frappe.db.exists("Estate Settings", company):
		return list(DEFAULT_EXIT_ROLES)
	return frappe.get_all("Estate Exit Form Role", filters={"parenttype": "Estate Settings", "parent": company}, pluck="role")


# -- saving Estate Settings -------------------------------------------------------------------


def _label(field):
	return frappe.get_meta("Estate Settings").get_label(field)


def changed_fields(doc, before) -> list:
	"""[(field, old, new)] for the lifecycle settings this save changes."""
	out = [(f, int(before.get(f) or 0), int(doc.get(f) or 0)) for f in AUDITED if int(before.get(f) or 0) != int(doc.get(f) or 0)]
	old_roles = ", ".join(sorted(r.role for r in before.get(ROLE_TABLE) or []))
	new_roles = ", ".join(sorted(r.role for r in doc.get(ROLE_TABLE) or []))
	if old_roles != new_roles:
		out.append((ROLE_TABLE, old_roles, new_roles))
	return out


def validate_settings(doc):
	before = doc.get_doc_before_save()
	if doc.is_new() and not doc.get(ROLE_TABLE):
		for role in DEFAULT_EXIT_ROLES:
			doc.append(ROLE_TABLE, {"role": role})
	bad = sorted({r.role for r in doc.get(ROLE_TABLE) or []} & set(EXCLUDED_ROLES))
	if bad:
		frappe.throw(_("These roles are never sent the exit form: {0}.").format(", ".join(bad)))
	for field in VALUES:
		if int(doc.get(field) or 0) < 0:
			frappe.throw(_("{0} cannot be negative.").format(_label(field)))
	for switch, needed in NEEDS.items():
		missing = [n for n in needed if not doc.get(n)]
		if doc.get(switch) and missing:
			frappe.throw(_("{0} needs {1} switched on.").format(_label(switch), ", ".join(_label(n) for n in missing)))
	for switch in NOT_BUILT:
		if doc.get(switch) and (not before or not before.get(switch)):
			frappe.throw(_("{0} is not built yet, so it cannot be switched on.").format(_label(switch)))
	if not before:
		return
	changes = changed_fields(doc, before)
	if not changes:
		doc.lifecycle_change_reason = None
		return
	_refuse_with_work_open(doc.company, {f for f, old, new in changes if old and not new})
	if not (doc.lifecycle_change_reason or "").strip():
		frappe.throw(_("Give a reason for change: a Resident lifecycle setting was changed."))
	doc.flags.lifecycle_changes = changes


def _apply_changes(company, changed: dict):
	"""What a switch does to work already in progress (addendum §9 rule 4)."""
	if changed.get("enable_landlord_clearance") == 0:
		from estate_ops.portal import moveout

		moveout.clearance_switched_off(company)
	if changed.get("enable_ownership_change") == 0:
		from estate_ops.portal import ownership

		ownership.switched_off(company)
	if changed.get("enable_credit_refund") == 1:
		from estate_ops.billing import transfers

		transfers.ensure_refunds_account(company)


def _refuse_with_work_open(company, switched_off):
	if "enable_short_let" in switched_off:
		flagged = frappe.get_all("Unit", filters={"company": company, "is_short_let": 1}, pluck="name")
		if flagged:
			frappe.throw(_("These units are flagged short-let: clear the flag first: {0}").format(", ".join(flagged)))
	if "enable_two_step_moveout" in switched_off:
		open_requests = frappe.get_all("Move Out Request", filters={"company": company, "status": ["not in", ["Completed", "Cancelled"]]}, pluck="name")
		if open_requests:
			frappe.throw(_("Complete or cancel these Move Out Requests first: {0}").format(", ".join(open_requests)))
	if "enable_access_hold" in switched_off:
		held = frappe.get_all("Access Hold", filters={"company": company, "status": ["!=", "Closed"]}, pluck="unit")
		if held:
			frappe.throw(_("Lift the access hold on these units first (and any awaiting payment must be paid): {0}").format(", ".join(sorted(set(held)))))


def after_save(doc):
	"""Called from on_change, which runs after the version log is written: the reason is in that version, then cleared."""
	changes = doc.flags.pop("lifecycle_changes", None)
	if not changes:
		return
	_apply_changes(doc.company, {f: new for f, old, new in changes})
	reason = doc.lifecycle_change_reason.strip()
	detail = "; ".join(f"{_label(f)}: {old} -> {new}" for f, old, new in changes)
	frappe.get_doc(
		{
			"doctype": "Staff Action Log", "acted_by": frappe.session.user, "outcome": "Settings change", "company": doc.company,
			"action": "Resident lifecycle setting changed", "reference_doctype": "Estate Settings", "reference_name": doc.name,
			"detail": f"{detail}. Reason: {reason}"[:500],
		}
	).insert(ignore_permissions=True)
	doc.db_set("lifecycle_change_reason", None, update_modified=False)
