"""Staff access on an estate, by level (spec section 10).

An Estate President or Estate Administrator manages the estate's staff here, and only with roles **below their own
level** (roles.py): the Estate President appoints and removes Estate Administrators; an Estate Administrator manages
Estate Office, Finance Office, Auditor and Security Gate, and cannot appoint another Estate Administrator. Nobody on the
estate assigns System Manager or the Master role. They refuse Administrator, the Master user, anyone at or above the
actor's level, and the actor's own account. Every change needs a reason, is written to the append-only Staff Access Log
and is emailed to the estate's System Managers.

An estate role comes with the other roles of its Role Profile (the Estate Administrator's include Accounts Manager): removing
the estate role removes those too, unless another role the person keeps provides them."""

import frappe
from frappe import _
from frappe.utils import escape_html, getdate, nowdate

from estate_ops import roles as R

PRESIDENT = R.PRESIDENT
STAFF_ROLES = (R.ADMIN, R.OFFICE, R.FINANCE, R.GATE, R.AUDITOR)  # what the estate's staff pages assign
AUTOMATIC = {"All", "Guest", "Desk User"}
LOG = "Staff Access Log"


# --- who may do what ------------------------------------------------------------------------------------------------
def _actor() -> str:
	user = frappe.session.user
	if user in ("Administrator", "Guest") or not ({R.PRESIDENT, R.ADMIN} & set(frappe.get_roles(user))):
		frappe.throw(_("Managing staff access is an Estate President or Estate Administrator action."), frappe.PermissionError)
	return user


def _companies(user: str) -> set:
	companies = set(frappe.get_all("User Permission", filters={"user": user, "allow": "Company"}, pluck="for_value"))
	companies.add(frappe.db.get_value("User", user, "estate_company"))
	return {c for c in companies if c}


def _held(user: str) -> set:
	return set(frappe.get_all("Has Role", filters={"parent": user, "parenttype": "User"}, pluck="role"))


def _refusal(actor: str, user: str) -> str | None:
	"""Why the actor may not touch this account, or None."""
	if user in ("Administrator", "Guest"):
		return _("The Administrator and Guest accounts cannot be changed here.")
	if user == actor:
		return _("You cannot change your own access.")
	roles = _held(user)
	if "System Manager" in roles or R.MASTER in roles:
		return _("A System Manager's access can only be changed by a System Manager.")
	if R.level_of(user) >= R.level_of(actor):
		return _("You can only change the access of staff below your own level.")
	if "Customer" in roles:
		return _("This is a resident login, not a staff account.")
	theirs = _companies(user)
	if not theirs or not theirs <= _companies(actor):
		return _("This person is not staff of your estate.")
	return None


def _target(actor: str, user: str, reason: str):
	if not user or not frappe.db.exists("User", user):
		frappe.throw(_("No such user."))
	user = frappe.db.get_value("User", user, "name")  # the stored spelling, whatever the caller typed
	if why := _refusal(actor, user):
		frappe.throw(why, frappe.PermissionError)
	reason = (reason or "").strip()
	if len(reason) < 3:
		frappe.throw(_("Give a reason."))
	return frappe.get_doc("User", user), reason[:500]


# --- roles and role profiles ----------------------------------------------------------------------------------------
def _profile_roles(profile: str) -> set:
	return set(frappe.get_all("Has Role", filters={"parent": profile, "parenttype": "Role Profile"}, pluck="role"))


def _remove_roles(doc, removing: set) -> set:
	"""Take these estate roles (and what came with them) off the User document. Returns the roles taken off."""
	before = {r.role for r in doc.roles}
	profiles = [p.role_profile for p in doc.get("role_profiles") or []]
	dropped = [p for p in profiles if _profile_roles(p) & removing]
	kept = [p for p in profiles if p not in dropped]
	keep = set().union(*(_profile_roles(p) for p in kept)) if kept else set()
	for role in (before & set(STAFF_ROLES)) - removing:
		keep |= {role} | _profile_roles(role)
	strip = set(removing)
	for name in list(removing) + dropped:
		strip |= _profile_roles(name)
	strip -= keep
	doc.set("role_profiles", [{"role_profile": p} for p in kept])
	doc.set("roles", [{"role": r} for r in sorted(before - strip)])
	if doc.meta.has_field("role_profile_name"):
		doc.role_profile_name = None
	return before & strip


def _add_role(doc, role: str) -> set:
	before = {r.role for r in doc.roles}
	profiles = [p.role_profile for p in doc.get("role_profiles") or []]
	bundle = _profile_roles(role)
	if bundle and (profiles or not before - AUTOMATIC):
		doc.append("role_profiles", {"role_profile": role})
	for name in sorted((bundle or {role}) - before):
		doc.append("roles", {"role": name})
	return (bundle or {role}) - before


def _fit_user_type(doc):
	"""A Security Gate only account is a Website User; anyone with a desk role is a System User."""
	roles = {r.role for r in doc.roles} - AUTOMATIC
	doc.user_type = "Website User" if not roles or roles == {"Security Gate"} else "System User"


def _save(doc):
	doc.flags.ignore_permissions = True
	doc.save()


# --- the record -----------------------------------------------------------------------------------------------------
def _record(actor, doc, action, roles, disabled, reason):
	company = sorted(_companies(doc.name) or _companies(actor))[0]
	frappe.get_doc(
		{"doctype": LOG, "acted_by": actor, "staff_user": doc.name, "action": action, "roles_changed": ", ".join(sorted(roles)),
		 "disabled": 1 if disabled else 0, "reason": reason, "company": company}
	).insert(ignore_permissions=True)
	from estate_ops.payments.gateway import email_system_managers

	try:
		email_system_managers(
			company, f"Staff access: {action.lower()} for {doc.full_name or doc.name}",
			f"<p>{escape_html(action)} by {escape_html(actor)} for {escape_html(doc.name)}.</p>"
			f"<p>Roles changed: {escape_html(', '.join(sorted(roles)) or 'none')}. Account disabled: {'yes' if disabled else 'no'}.</p>"
			f"<p>Reason: {escape_html(reason)}</p>",
		)
	except Exception:
		frappe.log_error(title="Staff access: System Managers not emailed")  # the change and its log entry stand


# --- the actions ----------------------------------------------------------------------------------------------------
@frappe.whitelist(methods=["POST"])
def revoke_access(user: str, reason: str):
	"""Remove every estate role from a staff account, disable it and sign it out."""
	from frappe.sessions import clear_sessions

	actor = _actor()
	doc, reason = _target(actor, user, reason)
	held = {r.role for r in doc.roles} & {r for r in STAFF_ROLES if R.may_assign(r, actor)}
	if not held:
		frappe.throw(_("This account holds no estate staff role."))
	removed = _remove_roles(doc, held)
	doc.enabled = 0
	_fit_user_type(doc)
	_save(doc)
	clear_sessions(doc.name, force=True)
	_record(actor, doc, "Revoke access", removed, True, reason)
	return {"user": doc.name, "removed": sorted(removed)}


@frappe.whitelist(methods=["POST"])
def remove_role(user: str, role: str, reason: str):
	"""Remove one estate role; the account stays as it is otherwise."""
	actor = _actor()
	doc, reason = _target(actor, user, reason)
	if role not in STAFF_ROLES or not R.may_assign(role, actor):
		frappe.throw(_("You can only remove roles below your own level."), frappe.PermissionError)
	if role not in {r.role for r in doc.roles}:
		frappe.throw(_("This account does not hold {0}.").format(role))
	removed = _remove_roles(doc, {role})
	_fit_user_type(doc)
	_save(doc)
	_record(actor, doc, "Remove role", removed, False, reason)
	return {"user": doc.name, "removed": sorted(removed)}


@frappe.whitelist(methods=["POST"])
def grant_role(user: str, role: str, reason: str, expires_on: str = None):
	"""Give an existing staff account of this estate one estate role. An account disabled by "Revoke access" is enabled
	again; one disabled any other way stays for a System Manager."""
	actor = _actor()
	doc, reason = _target(actor, user, reason)
	if role not in STAFF_ROLES or not R.may_assign(role, actor):
		frappe.throw(_("You can only give roles below your own level."), frappe.PermissionError)
	if role in {r.role for r in doc.roles}:
		frappe.throw(_("This account already holds {0}.").format(role))
	if not doc.enabled:
		last = frappe.get_all(LOG, filters={"staff_user": doc.name, "disabled": 1}, fields=["action"], limit=1)
		if not last:
			frappe.throw(_("This account was not disabled by a President: ask a System Manager."), frappe.PermissionError)
		doc.enabled = 1
	elif doc.user_type != "System User" and not ({r.role for r in doc.roles} & set(STAFF_ROLES)):
		frappe.throw(_("This is not a staff account: ask a System Manager."), frappe.PermissionError)
	if role == "Auditor":
		if not expires_on or getdate(expires_on) < getdate(nowdate()):
			frappe.throw(_("An Auditor needs an expiry date that has not passed."))
		doc.auditor_expires_on = expires_on
	added = _add_role(doc, role)
	_fit_user_type(doc)
	_save(doc)
	_record(actor, doc, "Grant role", added, False, reason)
	return {"user": doc.name, "added": sorted(added)}


@frappe.whitelist()
def list_staff():
	"""The staff accounts of the President's estate that these actions can change."""
	actor = _actor()
	names = set(frappe.get_all("Has Role", filters={"parenttype": "User", "role": ["in", list(STAFF_ROLES)]}, pluck="parent"))
	names |= set(frappe.get_all(LOG, pluck="staff_user"))
	rows = []
	for name in sorted(names):
		if not frappe.db.exists("User", name) or _refusal(actor, name):
			continue
		info = frappe.db.get_value("User", name, ["full_name", "enabled"], as_dict=True)
		rows.append({"user": name, "full_name": info.full_name, "enabled": info.enabled, "roles": sorted(_held(name) & set(STAFF_ROLES))})
	return {"staff": rows, "roles": [r for r in STAFF_ROLES if R.may_assign(r, actor)]}
