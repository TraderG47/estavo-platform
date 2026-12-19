"""ESTAVO Master on a tenant site (spec section 10).

* The site's **Master user** is created at provisioning (and checked on every migrate): a System User with every estate
  role, System Manager and the ESTAVO Master role, **no password**, hidden from tenant user lists.
* It is entered **only** through a one-time, short-lived signed link minted by `ops/master.py open` (later the Master
  console): Ed25519 with the Master key (not the licence key), audience = this site, about 60 s, a nonce used once,
  an optional "as user" target and a mandatory reason. The link opens a session as the Master user and, with a target,
  impersonates it through Frappe's own impersonation (its in-app alert and "Security Alert" e-mail are kept).
* **Administrator and the Master user cannot log in over HTTP** on a tenant domain (password, login link, reset, API
  key): the answer is exactly the one an unknown user gets. Administrator works only from bench.
* Every entry and impersonation is written to the read-only **Master Action Log**.
"""

import base64
import json
import time

import frappe
from frappe.utils import now_datetime

from estate_ops import master_keys
from estate_ops.masterlink import MasterLinkInvalid, verify_link as _verify

MASTER_USER = "master@estavo.example"
MASTER_ROLE = "ESTAVO Master"
LOG = "Master Action Log"
UNKNOWN_USER = "Invalid login credentials"  # Frappe's own answer for an unknown user


# --- the Master user ---------------------------------------------------------------------------------------------

def ensure_master_user():
	"""Create or repair the site's Master user (after_install, after_migrate). Idempotent."""
	from estate_ops import roles

	if not frappe.db.exists("User", MASTER_USER):
		frappe.get_doc({
			"doctype": "User", "email": MASTER_USER, "first_name": "ESTAVO", "last_name": "Master",
			"user_type": "System User", "send_welcome_email": 0, "enabled": 1,
		}).insert(ignore_permissions=True)
	user = frappe.get_doc("User", MASTER_USER)
	# every estate role except Auditor: an Auditor holds no other role and has an expiry date (auditor/setup.py)
	want = {roles.MASTER, roles.SYSTEM_MANAGER, *roles.ESTATE_ROLES} - {roles.AUDITOR}
	have = {r.role for r in user.roles}
	missing = [r for r in sorted(want - have) if frappe.db.exists("Role", r)]
	if missing or user.user_type != "System User" or not user.enabled:
		for r in missing:
			user.append("roles", {"role": r})
		user.user_type, user.enabled = "System User", 1
		user.flags.ignore_permissions = True
		user.flags.estavo_master_setup = True
		user.save()
	_grant_impersonate()
	# no password, ever: a stored one is removed (a reset e-mail goes to an .invalid address)
	frappe.db.delete("__Auth", {"doctype": "User", "name": MASTER_USER, "fieldname": "password"})


def _grant_impersonate():
	"""Frappe's impersonation needs the "impersonate" right on User; only the Master role gets it. add_permission copies
	User's standard permissions into Custom DocPerm first, so nobody else's rights change."""
	from frappe.permissions import add_permission, update_permission_property

	if not frappe.db.exists("Role", MASTER_ROLE):
		return
	if not frappe.db.exists("Custom DocPerm", {"parent": "User", "role": MASTER_ROLE, "permlevel": 0}):
		add_permission("User", MASTER_ROLE, 0)
	for ptype in ("read", "impersonate"):
		if frappe.db.has_column("Custom DocPerm", ptype):
			update_permission_property("User", MASTER_ROLE, 0, ptype, 1, validate=False)


def is_master_session() -> bool:
	"""The request runs as the Master, directly or impersonating someone."""
	if frappe.session.user == MASTER_USER:
		return True
	data = getattr(getattr(frappe.local, "session_obj", None), "data", None)
	impersonator = (data or {}).get("data", {}).get("impersonated_by") if isinstance(data, dict) else None
	if impersonator is None and data is not None:
		impersonator = getattr(getattr(data, "data", None), "impersonated_by", None)
	return impersonator == MASTER_USER


# --- refusing Administrator and the Master over HTTP --------------------------------------------------------------

def on_login(login_manager):
	"""Password, login link and any other login: Administrator never, the Master user only through its signed link."""
	user = login_manager.user
	if not getattr(frappe.local, "request", None):
		return  # bench, console, tests
	if user == "Administrator" or (user == MASTER_USER and not frappe.flags.estavo_master_link):
		login_manager.fail(UNKNOWN_USER, user=user)


LOGIN_AS_NOBODY = "nobody@login-refused.invalid"  # no such user: Frappe answers exactly as for any unknown login


def _login_user(usr: str) -> str | None:
	"""The user a login name means, as Frappe resolves it (name, e-mail, mobile or username)."""
	usr = (usr or "").strip()
	if not usr:
		return None
	if usr.lower() == "administrator":
		return "Administrator"
	for field in ("name", "email", "mobile_no", "username"):
		if frappe.db.has_column("User", field) and (name := frappe.db.get_value("User", {field: usr}, "name")):
			return name
	return None


def refuse_protected_login():
	"""A password login as Administrator or the Master user is turned into a login as nobody before Frappe sees it, so the
	answer is exactly an unknown user's: no 2FA prompt (which would tell a right password from a wrong one), no session.
	on_login stays as the second guard for the other login paths."""
	if frappe.form_dict.get("cmd") != "login" and getattr(frappe.local.request, "path", "") != "/api/method/login":
		return
	if _login_user(frappe.form_dict.get("usr")) in ("Administrator", MASTER_USER):
		frappe.form_dict["usr"] = LOGIN_AS_NOBODY


def before_request():
	"""A password login, an API key or an old session of Administrator is refused like an unknown user."""
	if getattr(frappe.local, "request", None) is None:
		return
	refuse_protected_login()
	if frappe.session.user == "Administrator":
		frappe.local.login_manager.logout() if hasattr(frappe.local, "login_manager") else None
		frappe.throw(UNKNOWN_USER, frappe.AuthenticationError)


# --- the signed link ---------------------------------------------------------------------------------------------

def log_action(action: str, *, target: str = "", reason: str = "", link_id: str = "", details: str = ""):
	frappe.get_doc({
		"doctype": LOG, "action": action, "target": target[:140], "reason": (reason or "")[:500], "link_id": link_id,
		"done_on": now_datetime(), "ip": getattr(frappe.local, "request_ip", None) or "", "details": details[:2000],
	}).insert(ignore_permissions=True)


@frappe.whitelist(allow_guest=True, methods=["GET"])
def enter(token: str):
	"""GET /api/method/estate_ops.master.enter?token=... : one use, then a desk session as the Master (and the target)."""
	try:
		payload = _verify(token, site=frappe.local.site, keys=master_keys.PUBLIC_KEYS)
		if frappe.db.exists(LOG, {"link_id": payload["nonce"]}):
			raise MasterLinkInvalid("link already used")
	except MasterLinkInvalid:
		frappe.local.response["http_status_code"] = 404
		frappe.local.response["message"] = "Not found"
		return
	ensure_master_user()
	log_action("Enter", target=payload.get("as") or "", reason=payload["reason"], link_id=payload["nonce"])
	frappe.db.commit()  # the nonce is spent even if what follows fails
	frappe.flags.estavo_master_link = True
	frappe.local.login_manager.login_as(MASTER_USER)
	if payload.get("as"):
		from frappe.core.doctype.user.user import impersonate

		impersonate(payload["as"], payload["reason"])
		log_action("Impersonate", target=payload["as"], reason=payload["reason"], link_id=payload["nonce"] + "/as")
	frappe.db.commit()
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = "/desk"
