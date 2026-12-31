"""The read-only "Auditor" role for external auditors, and the System Manager's rights across the estate.

Everything here is idempotent and runs on every migrate (``after_migrate``), like the Payment Gateway user:

* the role (desk access, 2FA required), its read / print / export / report rights, the Accounts reports it may open,
  and its one workspace, "Audit";
* what an auditor's account must look like (a named System User, only this role, a mandatory expiry date) and the
  daily job that disables an account past its date (also checked at every login and request);
* the System Manager's read and write on every permission level of the estate's doctypes;
* the phone and email that Customer mirrors from the primary Contact are moved to permission level 1, so an auditor
  (who has no Contact access) cannot read them there either.

No auditor user is created here. See docs/roles.md ("Auditor").
"""

import frappe
from frappe import _
from frappe.utils import add_days, getdate, nowdate

ROLE = "Auditor"
AUDIT_WORKSPACE = "Audit"
EXPIRY_FIELD = "auditor_expires_on"
RIGHTS = ("read", "print", "export", "report")
ALL_RIGHTS = ("read", "write", "create", "submit", "cancel", "delete", "amend", "print", "email", "report", "export", "import", "share")

# Doctypes the auditor reads. Estate doctypes whose rights live in their own DocType JSON are not listed here
# (Gateway Transaction, Gateway Event, Levy Run, Infraction, Access Hold); they carry the role there.
AUDITOR_DOCTYPES = (
	"GL Entry", "Journal Entry", "Sales Invoice", "Payment Entry", "Bank Transaction", "Bank Reconciliation Tool",
	"Customer", "Company", "Account", "Cost Center", "Fiscal Year", "Unit", "Building", "Block", "Estate Notice", "LAWMA Defaulter", "Staff Action Log",
)  # Sales Invoice also covers credit notes (is_return)
IN_DOCTYPE_JSON = ("Gateway Transaction", "Gateway Event", "Levy Run", "Infraction", "Access Hold")
REPORTS = (
	"General Ledger", "Trial Balance", "Profit and Loss Statement", "Balance Sheet", "Accounts Receivable",
	"Collections vs Billed", "Bank Reconciliation Statement", "Refunds Due", "Announcement reach",
	"Income Excluding LAWMA", "Vacant units", "LAWMA Defaulters",
	"Occupancy board", "Vacancy report", "Rent roll", "Rent arrears", "Lease calendar", "Occupancy rate", "Owner statement",  # 31 Dec: the rental reports are about money and tenancies, so the auditor opens them  # 26 Dec: the estate's finance and unit reports
	"Subscriber Payment Log", "Staff actions on related accounts",  # Gabriel's rule (Q64): everything about money or staff conduct, even where it names people
)
# Reports the auditor does NOT open (Gabriel's rule, Q64, 26 Dec): the auditor opens everything about money or staff conduct, even where it names people,
# and not what is personal but not financial: visitors and gate movements, guards, former residents' contact details, residents' message and WhatsApp
# status, and the ownership records. The auditor has no access to those records by design (NO_ACCESS below).
REPORTS_KEPT_FROM_THE_AUDITOR = (
	"Access Code History", "Former Residents", "Gate Duty", "Guards without a Gate Guard record", "Message dry run", "Not Opted In", "Ownership conflicts",
)  # "LAWMA Fees Payable" is a General Ledger shortcut (account filter), not a report of its own

# What the auditor must never reach (checked by the tests): no row at all on these.
NO_ACCESS = (
	"Estate Payment Gateway", "User", "Role", "Estate Settings", "WhatsApp Message Log", "Estate Notification Log",
	"Access Code", "Access Code Use", "Contact", "Estate Payment Gateway Company", "Gateway Change Log",
)

# The System Manager gets read and write at every permission level of these ERPNext doctypes (estate-relevant ones).
# GL Entry is deliberately read-only for everybody: the ledger is only ever written by posting a voucher.
SYSTEM_MANAGER_ERPNEXT = (
	"Customer", "Issue", "Payment Entry", "Sales Invoice", "Journal Entry", "Account", "Cost Center",
	"Mode of Payment", "Item", "Bank Account", "Bank Transaction", "Fiscal Year", "Company",
)
# Records the system writes and nobody edits by hand, so even a System Manager is read-only on them (audit trail).
READ_ONLY_FOR_EVERYONE = ("Staff Action Log", "Gateway Event", "Gateway Change Log", "Gateway Transaction", "Resident Archive Log", "Link Trace", "Staff Access Log",
	"Access Hold", "Move Out Request", "Ownership Change Request",
	"WhatsApp Status Event",
	"Gate Key", "Gate Session", "Gate Guard Action Log", "Gate Exit Check", "Manual Gate Entry",
	"Approval Request", "Master Action Log", "Building Payee Change", "Lease Change Log", "Rent Schedule", "Rent Handover", "Rent Review", "Renewal Offer", "Quit Notice", "Lease Move Out", "Exit Certificate", "Occupancy Snapshot", "ISP Service Link", "ISP Hold", "ISP Outbox", "ISP Call Log", "ISP Event", "Renter Application", "Renter ID File", "Renter ID View")  # the Meta delivery receipts; Move Out and Ownership Change Request change only through their actions

CUSTOMER_PRIVATE_FIELDS = ("mobile_no", "email_id")  # mirrored from the primary Contact; moved to permission level 1
NOT_GIVEN_PRIVATE_FIELDS = {ROLE, "Customer", "Payment Gateway Service", "Guest", "All"}

SHORTCUTS = [
	("GL Entry", "DocType"), ("Journal Entry", "DocType"), ("Sales Invoice", "DocType"), ("Payment Entry", "DocType"),
	("Bank Transaction", "DocType"), ("Gateway Transaction", "DocType"), ("Gateway Event", "DocType"),
	("Levy Run", "DocType"), ("Infraction", "DocType"), ("Customer", "DocType"), ("Unit", "DocType"),
] + [(r, "Report") for r in REPORTS]


def after_migrate():
	if frappe.flags.in_install:
		return
	ensure_role()
	protect_customer_contact_fields()  # first: the level-1 fields must exist before anyone's levels are counted
	ensure_auditor_permissions()
	ensure_finance_reads_staff_actions()
	ensure_system_manager_permissions()
	ensure_custom_roles()
	ensure_two_factor()
	ensure_workspace()


# --- the role -------------------------------------------------------------------------------------------------------
def ensure_role():
	if not frappe.db.exists("Role", ROLE):
		frappe.get_doc({"doctype": "Role", "role_name": ROLE, "desk_access": 1, "two_factor_auth": 1}).insert(ignore_permissions=True)
	else:
		frappe.db.set_value("Role", ROLE, {"desk_access": 1, "two_factor_auth": 1, "disabled": 0})


def _levels(doctype):
	return sorted({(df.permlevel or 0) for df in frappe.get_meta(doctype).fields} | {0})


def _set(doctype, role, level, on=(), off=()):
	"""Make `role` hold exactly `on` (and none of `off`) at `level`; leave its other rights as they are."""
	from frappe.permissions import add_permission, update_permission_property

	add_permission(doctype, role, level)  # copies the standard rights across first if the doctype had no Custom DocPerm
	for right in on:
		update_permission_property(doctype, role, level, right, 1)
	for right in off:
		update_permission_property(doctype, role, level, right, 0)


def ensure_auditor_permissions():
	"""Read, print, export and report on the listed doctypes, and no other right anywhere."""
	for doctype in AUDITOR_DOCTYPES:
		if not frappe.db.exists("DocType", doctype):
			continue
		_set(doctype, ROLE, 0, on=RIGHTS, off=[r for r in ALL_RIGHTS if r not in RIGHTS])
	# anything else the role holds on a doctype outside the list is removed (the role is read-only and nothing more)
	allowed = set(AUDITOR_DOCTYPES) | set(IN_DOCTYPE_JSON)
	# ERPNext ships its own "Auditor" rows (email and share on some doctypes); they apply wherever a doctype has no
	# Custom DocPerm, so each such doctype gets custom rows: read-only on the listed doctypes, nothing elsewhere.
	standard = set(frappe.get_all("DocPerm", filters={"role": ROLE, "parenttype": "DocType"}, pluck="parent"))
	for doctype in sorted(standard - set(AUDITOR_DOCTYPES)):
		if frappe.db.exists("DocType", doctype) and not frappe.db.exists("Custom DocPerm", {"parent": doctype}):
			_set(doctype, ROLE, 0, on=RIGHTS if doctype in allowed else (), off=[r for r in ALL_RIGHTS if doctype not in allowed or r not in RIGHTS])
	for row in frappe.get_all("Custom DocPerm", filters={"role": ROLE}, fields=["name", "parent", "permlevel"]):
		if row.parent not in allowed or row.permlevel:
			frappe.delete_doc("Custom DocPerm", row.name, ignore_permissions=True, force=True)


def ensure_finance_reads_staff_actions():
	"""The Finance Office reads the Staff Action Log (the report "Staff actions on related accounts" is for the Administrator, the President, the
	Finance Office and the Auditor, Gabriel 26 Dec). Granted here, not only in the DocType file, because the System Manager's custom permissions
	replace a DocType file's rows on a migrated site."""
	if frappe.db.exists("DocType", "Staff Action Log") and frappe.db.exists("Role", "Finance Office"):
		_set("Staff Action Log", "Finance Office", 0, on=("read", "report"), off=[r for r in ALL_RIGHTS if r not in ("read", "report")])


def ensure_custom_roles():
	"""Let the auditor open the reports in REPORTS, and close the ones in REPORTS_KEPT_FROM_THE_AUDITOR. A Custom Role REPLACES a report's own roles,
	so each migrate brings it up to the report's own roles (a role added to the report later reaches the Custom Role) with the auditor added, or
	removed for a kept report."""
	for report in (*REPORTS, *REPORTS_KEPT_FROM_THE_AUDITOR):
		if not frappe.db.exists("Report", report):
			continue
		keep_out = report in REPORTS_KEPT_FROM_THE_AUDITOR
		name = frappe.db.get_value("Custom Role", {"report": report}, "name")
		if keep_out and not name:
			continue
		own = frappe.get_all("Has Role", filters={"parenttype": "Report", "parent": report}, pluck="role")
		doc = frappe.get_doc("Custom Role", name) if name else frappe.get_doc({"doctype": "Custom Role", "report": report, "roles": [{"role": r} for r in own]})
		have = {r.role for r in doc.roles}
		changed = False
		for role in own:
			if role not in have:
				doc.append("roles", {"role": role})
				changed = True
		if keep_out and ROLE in have:
			doc.roles = [r for r in doc.roles if r.role != ROLE]
			changed = True
		if not keep_out and ROLE not in have:
			doc.append("roles", {"role": ROLE})
			changed = True
		if changed or not name:
			doc.flags.ignore_permissions = True
			doc.save()


def ensure_two_factor():
	"""2FA is required for the role. Frappe applies it only while the site switch is on, and then only to users
	holding a role that asks for it, so this changes nothing for anybody else."""
	if not frappe.db.get_single_value("System Settings", "enable_two_factor_auth"):
		frappe.db.set_single_value("System Settings", "enable_two_factor_auth", 1)
	frappe.db.set_value("Role", ROLE, "two_factor_auth", 1)


# --- the System Manager ---------------------------------------------------------------------------------------------
def ensure_system_manager_permissions():
	"""Read and write for the System Manager at every permission level of the estate's ERPNext doctypes. Create, submit,
	cancel and delete are not touched. The estate's own doctypes carry the System Manager in their DocType JSON or
	fixtures; the test suite checks every one of them."""
	for doctype in SYSTEM_MANAGER_ERPNEXT:
		if not frappe.db.exists("DocType", doctype):
			continue
		for level in _levels(doctype):
			_set(doctype, "System Manager", level, on=("read", "write"))
	if frappe.db.exists("DocType", "GL Entry"):
		_set("GL Entry", "System Manager", 0, on=("read", "report"), off=("write",))


# --- Customer's mirrored contact details ----------------------------------------------------------------------------
def protect_customer_contact_fields():
	"""`mobile_no` and `email_id` on Customer are copies of the primary Contact's. Put them at permission level 1 and give
	level-1 read to every role that reads Customer today, except the auditor, the resident (portal) role and the gateway."""
	from frappe.custom.doctype.property_setter.property_setter import make_property_setter

	for field in CUSTOMER_PRIVATE_FIELDS:
		make_property_setter("Customer", field, "permlevel", 1, "Int", validate_fields_for_doctype=False)
	roles = frappe.get_all("Custom DocPerm", filters={"parent": "Customer", "permlevel": 0, "read": 1}, pluck="role")
	for role in sorted(set(roles) - NOT_GIVEN_PRIVATE_FIELDS):
		_set("Customer", role, 1, on=("read",))
	for row in frappe.get_all("Custom DocPerm", filters={"parent": "Customer", "permlevel": 1, "role": ["in", list(NOT_GIVEN_PRIVATE_FIELDS)]}, pluck="name"):
		frappe.delete_doc("Custom DocPerm", row, ignore_permissions=True, force=True)


# --- the Audit workspace --------------------------------------------------------------------------------------------
def ensure_workspace():
	import json

	blocks = [{"id": "h1", "type": "header", "data": {"text": '<span class="h4"><b>Audit (read-only)</b></span>', "col": 12}}]
	shortcuts = []
	for i, (name, kind) in enumerate(SHORTCUTS):
		if kind == "DocType" and not frappe.db.exists("DocType", name):
			continue
		if kind == "Report" and not frappe.db.exists("Report", name):
			continue
		blocks.append({"id": f"s{i}", "type": "shortcut", "data": {"shortcut_name": name, "col": 3}})
		shortcuts.append({"label": name, "type": kind, "link_to": name, "doc_view": "List" if kind == "DocType" else ""})
	blocks.append({"id": "n1", "type": "paragraph", "data": {"text": "Read, print and export only. Every read and export is recorded in the Access Log."}})
	values = {
		"label": AUDIT_WORKSPACE, "title": AUDIT_WORKSPACE, "module": "Estate Ops", "public": 1, "is_hidden": 0,
		"icon": "review", "content": json.dumps(blocks), "sequence_id": 90,
	}
	exists = frappe.db.exists("Workspace", AUDIT_WORKSPACE)
	if exists:
		doc = frappe.get_doc("Workspace", AUDIT_WORKSPACE)
		doc.update(values)
	else:
		doc = frappe.get_doc({"doctype": "Workspace", **values})
	doc.set("shortcuts", [])
	for row in shortcuts:
		doc.append("shortcuts", row)
	doc.set("roles", [])
	for role in (ROLE, "System Manager"):
		doc.append("roles", {"role": role})
	doc.flags.ignore_permissions = True
	doc.save() if exists else doc.insert()


def block_other_modules(user_doc):
	"""An auditor's desk shows the Audit workspace only: every module except Estate Ops is blocked for them."""
	have = {r.module for r in frappe.get_all("Block Module", filters={"parent": user_doc.name, "parenttype": "User"}, fields=["module"])}
	for module in frappe.get_all("Module Def", pluck="name"):
		if module != "Estate Ops" and module not in have:
			frappe.get_doc({"doctype": "Block Module", "parent": user_doc.name, "parenttype": "User", "parentfield": "block_modules", "module": module}).insert(ignore_permissions=True)


# --- the auditor's account ------------------------------------------------------------------------------------------
def is_auditor_roles(roles) -> bool:
	return ROLE in set(roles)


def validate_user(doc, method=None):
	"""User.validate: the shape an auditor's account must have. A named System User, this role only, an expiry date."""
	if doc.name in ("Administrator", "Guest") or frappe.flags.in_install:
		return
	roles = {r.role for r in doc.get("roles") or []} - {"All", "Guest", "Desk User"}
	if ROLE not in roles:
		return
	_guard_own_account(doc)
	if roles != {ROLE}:
		frappe.throw(_("An Auditor holds no other role: remove {0}.").format(", ".join(sorted(roles - {ROLE}))))
	if doc.user_type != "System User":
		frappe.throw(_("An Auditor is a System User (a named desk login)."))
	expiry = doc.get(EXPIRY_FIELD)
	if not expiry:
		frappe.throw(_("An Auditor needs an expiry date (the day the account stops working)."))
	if doc.enabled and getdate(expiry) < getdate(nowdate()):
		frappe.throw(_("The expiry date {0} has passed: choose a later date before enabling this auditor.").format(expiry))
	if not frappe.get_system_settings("enable_two_factor_auth"):
		frappe.throw(_("Two-factor authentication is switched off for the site; it is required for an Auditor."))


GUARDED_FIELDS = ("enabled", "user_type", EXPIRY_FIELD, "role_profile_name")


def _guard_own_account(doc):
	"""Frappe shares a user's own User record with them (so they can edit their profile). An auditor may not use that to
	move their expiry date, re-enable themselves or change their roles or modules."""
	if frappe.session.user != doc.name or doc.is_new():
		return
	before = doc.get_doc_before_save()
	if not before:
		return
	changed = [f for f in GUARDED_FIELDS if str(doc.get(f) or "") != str(before.get(f) or "")]
	if {r.role for r in doc.get("roles") or []} != {r.role for r in before.get("roles") or []}:
		changed.append("roles")
	if {r.module for r in doc.get("block_modules") or []} != {r.module for r in before.get("block_modules") or []}:
		changed.append("block_modules")
	if changed:
		frappe.throw(_("An auditor cannot change {0} on their own account.").format(", ".join(changed)), frappe.PermissionError)


def apply_to_user(doc, method=None):
	"""User.on_update: the auditor lands on the Audit workspace and sees no other module."""
	if doc.name in ("Administrator", "Guest") or frappe.flags.in_install or doc.get("user_type") != "System User":
		return
	roles = {r.role for r in doc.get("roles") or []}
	if ROLE not in roles:
		return
	if frappe.db.exists("Workspace", AUDIT_WORKSPACE):
		frappe.db.set_value("User", doc.name, "default_workspace", AUDIT_WORKSPACE, update_modified=False)
	block_other_modules(doc)


def _expired(user: str) -> bool:
	expiry = frappe.db.get_value("User", user, EXPIRY_FIELD)
	return not expiry or getdate(expiry) < getdate(nowdate())


def disable_expired():
	"""Daily and hourly job: an auditor past the expiry date (or without one) is disabled and signed out."""
	from frappe.sessions import clear_sessions

	users = frappe.get_all("Has Role", filters={"role": ROLE, "parenttype": "User"}, pluck="parent")
	for user in set(users):
		if frappe.db.get_value("User", user, "enabled") and _expired(user):
			frappe.db.set_value("User", user, "enabled", 0)
			clear_sessions(user, force=True)
			frappe.logger("estate_ops").info(f"Auditor {user} disabled: expiry date reached")
	frappe.db.commit()


def _refuse_if_expired(user: str):
	if not user or user in ("Guest", "Administrator"):
		return
	if _is_auditor(user) and _expired(user):
		frappe.db.set_value("User", user, "enabled", 0)
		frappe.db.commit()
		raise frappe.AuthenticationError(_("This auditor account has expired."))


def on_login(login_manager=None):
	"""Login hook: an expired auditor cannot sign in, even before the job has run."""
	_refuse_if_expired(getattr(login_manager, "user", None) or frappe.session.user)


def auth_hook():
	"""Every authenticated request: an auditor whose date has passed is signed out at once."""
	_refuse_if_expired(frappe.session.user)


# --- doctypes the auditor must not reach even through Frappe's automatic roles ---------------------------------------
def _is_auditor(user=None) -> bool:
	"""Administrator holds every role (get_roles returns them all), so it is never treated as an auditor."""
	user = user or frappe.session.user
	return user not in ("Administrator", "Guest") and ROLE in frappe.get_roles(user)


def contact_permission_query(user=None):
	"""Contact: an auditor lists nothing (the automatic All role would otherwise let them create and read their own)."""
	return "1=0" if _is_auditor(user) else ""


def user_permission_query(user=None):
	user = user or frappe.session.user
	if _is_auditor(user):
		return f"`tabUser`.`name` = {frappe.db.escape(user)}"
	from estate_ops import master, roles

	if user == "Administrator" or roles.MASTER in frappe.get_roles(user):
		return ""
	return f"`tabUser`.`name` != {frappe.db.escape(master.MASTER_USER)}"  # the Master user is not in tenant lists


def role_permission_query(user=None):
	"""Role: an auditor lists no roles."""
	return "1=0" if _is_auditor(user) else ""


# A controller hook can only deny: it must return True for everybody it does not concern (None would deny).
def contact_has_permission(doc, ptype=None, user=None, **kwargs):
	return not _is_auditor(user)


def role_has_permission(doc, ptype=None, user=None, **kwargs):
	return not _is_auditor(user)


def user_has_permission(doc, ptype=None, user=None, **kwargs):
	"""User: an auditor may read their own record, nothing else (and the guarded fields cannot change, see above)."""
	user = user or frappe.session.user
	if _is_auditor(user) and not (ptype == "read" and doc.name == user):
		return False
	return True
