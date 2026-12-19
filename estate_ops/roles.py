"""The estate role set (spec section 10): one definition, used by every permission check in the app.

Roles are per estate (per site): definitions and permissions ship here and in the fixtures, identical for every estate;
assignments live only on each estate's site. Levels: Master > Estate President > Estate Administrator >
Estate Office = Finance Office > Auditor = Security Gate > Landlord = Resident. A role assigns only roles below its own
level; nobody on the estate assigns System Manager or the Master role."""

import frappe

MASTER = "ESTAVO Master"
PRESIDENT = "Estate President"
ADMIN = "Estate Administrator"
OFFICE = "Estate Office"
FINANCE = "Finance Office"
AUDITOR = "Auditor"  # ERPNext's own read-only Auditor role; we add read rights and never a write right
GATE = "Security Gate"
LANDLORD = "Landlord"
RESIDENT = "Resident"
SYSTEM_MANAGER = "System Manager"

ESTATE_ROLES = (PRESIDENT, ADMIN, OFFICE, FINANCE, AUDITOR, GATE, LANDLORD, RESIDENT)
DESK_ROLES = (PRESIDENT, ADMIN, OFFICE, FINANCE, AUDITOR)  # Security Gate works on /gate only
PORTAL_ROLES = (LANDLORD, RESIDENT)
LEVEL = {MASTER: 100, PRESIDENT: 50, ADMIN: 40, OFFICE: 30, FINANCE: 30, AUDITOR: 20, GATE: 20, LANDLORD: 10, RESIDENT: 10}
NEVER_ASSIGNED_ON_ESTATE = (SYSTEM_MANAGER, MASTER, "Administrator")

# Groups used by the checks. The platform roles (System Manager, the Master role) are added by `has_any`, so a group
# names only estate roles.
STAFF = (PRESIDENT, ADMIN, OFFICE, FINANCE)          # estate staff who act (not Auditor, not Security Gate)
OPERATIONS = (ADMIN, OFFICE)                          # units, occupants, move-in/out, notices, issues, access codes
FINANCE_WRITE = (ADMIN, FINANCE)                      # billing, invoices, payments, receipts
FINANCE_READ = (PRESIDENT, ADMIN, FINANCE, AUDITOR)   # finance reports and history
READ_ALL = (PRESIDENT, ADMIN, OFFICE, FINANCE, AUDITOR)
MANAGE = (ADMIN,)                                     # estate-wide changes (settings, regrouping, ownership)
GATE_STAFF = (GATE, ADMIN, OFFICE)                    # the gate page and its endpoints
APPROVERS = (PRESIDENT,)                              # sensitive actions (approvals.py)
PLATFORM = (SYSTEM_MANAGER, MASTER)


def roles_of(user: str | None = None) -> set:
	return set(frappe.get_roles(user or frappe.session.user))


def has_any(group, user: str | None = None) -> bool:
	"""True when the user holds a role of the group, or is the Master / a System Manager (bench, never a tenant)."""
	user = user or frappe.session.user
	if user == "Administrator":
		return True
	have = roles_of(user)
	return bool(have & set(group)) or bool(have & set(PLATFORM))


def require(group, message: str = "Not permitted"):
	if frappe.session.user == "Guest" or not has_any(group):
		frappe.throw(message, frappe.PermissionError)


def level_of(user: str | None = None) -> int:
	user = user or frappe.session.user
	if user == "Administrator":
		return LEVEL[MASTER]
	have = roles_of(user)
	if have & set(PLATFORM):
		return LEVEL[MASTER]
	return max((LEVEL[r] for r in have if r in LEVEL), default=0)


def may_assign(role: str, actor: str | None = None) -> bool:
	"""A role is assignable only below the actor's own level; System Manager and the Master role never on the estate.
	Only the Master (platform level) may assign the Master role or System Manager."""
	actor = actor or frappe.session.user
	if role in NEVER_ASSIGNED_ON_ESTATE:
		return level_of(actor) >= LEVEL[MASTER] and role != "Administrator"
	if role not in LEVEL:
		return level_of(actor) >= LEVEL[MASTER]  # ERPNext/Frappe roles: platform only
	# staff are appointed by the Estate Administrator and above (spec 10), and only below the actor's own level
	return level_of(actor) >= LEVEL[ADMIN] and LEVEL[role] < level_of(actor)


def users_with(roles, enabled_only: bool = True) -> list:
	"""Enabled system/website users holding any of the roles (never Administrator, Guest or the Master user)."""
	from estate_ops.master import MASTER_USER

	return frappe.db.sql_list(
		"""select distinct u.name from tabUser u join `tabHas Role` r on r.parent = u.name and r.parenttype = 'User'
		where r.role in %(roles)s and u.name not in ('Administrator', 'Guest', %(master)s)"""
		+ (" and u.enabled = 1" if enabled_only else ""),
		{"roles": tuple(roles), "master": MASTER_USER},
	)
