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

def login_refused(user: str | None, master_link: bool = False) -> bool:
	"""Whether a login as `user` over HTTP ends like an unknown user's (spec sections 4.3 and 10).
	Rules off (before the admin channel is enforced): Administrator never, the Master only through its signed link.
	Rules on: an admin-only account (Administrator, the Master, any System Manager or ESTAVO Master) only on the admin channel,
	and the Master user still only through its signed link, since it has no password."""
	from estate_ops import channel

	if user == MASTER_USER and not master_link:
		return True
	if channel.enforcing():
		return channel.refuse_on_public(user)
	return user == "Administrator"


def on_login(login_manager):
	"""Password, login link and any other login: see login_refused."""
	user = login_manager.user
	if not getattr(frappe.local, "request", None):
		return  # bench, console, tests
	if login_refused(user, bool(frappe.flags.estavo_master_link)):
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


_GUARD_MARK = "_estavo_protected_login_guard"


def refuse_as_unknown(manager, usr: str):
	"""Frappe's answer for a user that does not exist: a failure counted for the IP, then fail() (401 "Invalid login
	credentials", the sign-in message, the authentication log under the name typed)."""
	from frappe.auth import get_login_attempt_tracker

	ip = getattr(frappe.local, "request_ip", None)
	tracker = get_login_attempt_tracker(ip) if ip else None
	tracker and tracker.add_failure_attempt()
	frappe.local.message_log = []
	manager.fail("Invalid login credentials", user=(usr or "").strip())  # raises


def install_login_guard():
	"""First guard (spec section 10): over HTTP, LoginManager.authenticate refuses Administrator and the Master user before
	the password is looked at, so neither a 2FA prompt nor a session can tell a right password from a wrong one.
	Installed when the app is imported, which Frappe does before it runs a login (like portal/signin.py)."""
	from frappe.auth import LoginManager

	if getattr(LoginManager.authenticate, _GUARD_MARK, False):
		return
	original = LoginManager.authenticate

	def authenticate(self, user=None, pwd=None):
		if getattr(frappe.local, "request", None) is not None:
			typed = user if user else frappe.form_dict.get("usr")
			if typed and login_refused(_login_user(typed)):
				refuse_as_unknown(self, typed)
		return original(self, user, pwd)

	authenticate.__wrapped__ = original
	setattr(authenticate, _GUARD_MARK, True)
	LoginManager.authenticate = authenticate


TWO_FACTOR_CACHE = ("_usr", "_pwd", "_otp_secret", "_token")  # frappe.twofactor.cache_2fa_data's keys, per tmp_id


def _is_login_request() -> bool:
	return frappe.form_dict.get("cmd") == "login" or getattr(frappe.local.request, "path", "") == "/api/method/login"


def refuse_protected_login():
	"""Second guard: a password login as Administrator or the Master user ends exactly like an unknown user's: 401
	"Invalid login credentials". (install_login_guard normally refuses it before this point.)

	Frappe runs the login itself (HTTPRequest -> LoginManager) before any before_request hook, so this cannot stop it
	starting: it undoes what a right password produced, whatever 2FA says - the cached 2FA data of the tmp_id (so the
	OTP step cannot be finished) or a session (when 2FA is off) - and then runs Frappe's own failure path for a user that
	does not exist. A wrong password already got that answer. on_login stays as the second guard for other login paths."""
	if not _is_login_request():
		return
	usr = frappe.form_dict.get("usr")
	if not login_refused(_login_user(usr)):
		return
	tmp_id = (frappe.local.response or {}).get("tmp_id")
	if tmp_id:
		for suffix in TWO_FACTOR_CACHE:
			frappe.cache.delete_value(f"{tmp_id}{suffix}")
	manager = getattr(frappe.local, "login_manager", None)
	if frappe.session.user in ("Administrator", MASTER_USER) and manager:
		manager.logout(user=frappe.session.user)
	frappe.local.response = frappe._dict()
	frappe.form_dict["usr"] = LOGIN_AS_NOBODY
	from frappe.auth import LoginManager

	refuse_as_unknown(manager or LoginManager.__new__(LoginManager), usr)


def before_request():
	"""A password login, an API key or an old session of Administrator is refused like an unknown user."""
	if getattr(frappe.local, "request", None) is None:
		return
	refuse_protected_login()
	guard_session()


def session_refused(user: str | None) -> bool:
	"""A session of this user is not honoured on this request. Rules off: Administrator's, anywhere (as before). Rules on: an
	admin-only account's session, unless the request came through the admin channel: a session replayed on the public path is
	ended, so a public session never carries Master rights."""
	from estate_ops import channel

	if channel.enforcing():
		return channel.refuse_on_public(user)
	return user == "Administrator"


def guard_session():
	"""Called before the request (cookie sessions) and after authentication (API keys, tokens): see session_refused."""
	if getattr(frappe.local, "request", None) is None:
		return
	if not session_refused(frappe.session.user) and not (frappe.session.user == MASTER_USER and operator_session_ended()):
		return
	if hasattr(frappe.local, "login_manager"):
		frappe.local.login_manager.logout()
	frappe.throw(UNKNOWN_USER, frappe.AuthenticationError)


def auth_hook():
	"""Frappe's auth_hooks run after API-key and token authentication has chosen the user: the same guard."""
	guard_session()


# --- the signed link ---------------------------------------------------------------------------------------------

def session_operator() -> str:
	"""The Flexsource operator behind this session (single sign-on, spec 4.4), or ""."""
	try:
		return (frappe.session.data.get("estavo_operator") or {}).get("email") or ""
	except Exception:
		return ""


def log_action(action: str, *, target: str = "", reason: str = "", link_id: str = "", details: str = ""):
	frappe.get_doc({
		"doctype": LOG, "action": action, "target": target[:140], "reason": (reason or "")[:500], "link_id": link_id,
		"done_on": now_datetime(), "ip": getattr(frappe.local, "request_ip", None) or "", "details": details[:2000],
		"operator": session_operator(),  # every entry of an operator's session names the operator
	}).insert(ignore_permissions=True)


def bind_operator(email: str, name: str, how: str, ttl: int):
	"""Record who is behind this Master session and when it must end (8 hours): in the session itself, so the next requests,
	the log and the revoke command all see it."""
	import time

	frappe.local.session.data["estavo_operator"] = {"email": email, "name": name, "how": how}
	frappe.local.session.data["estavo_operator_until"] = int(time.time()) + ttl
	if getattr(frappe.local, "session_obj", None) is not None:
		frappe.local.session_obj.update(force=True)


def operator_session_ended() -> bool:
	import time

	try:
		until = frappe.session.data.get("estavo_operator_until")
	except Exception:
		return False
	return bool(until) and time.time() > until


def break_glass_alert(payload: dict):
	"""A signed Master link was used: from single sign-on on, that is the break-glass path, so it is logged as such and alerted
	(e-mail to `estavo_alert_email` in the common site config, when set)."""
	body = (f"A signed Master link was used on {frappe.local.site}.\nLink id: {payload.get('nonce')}\nReason: {payload.get('reason')}\n"
	        f"As: {payload.get('as') or '(the Master user)'}\nFrom: {getattr(frappe.local, 'request_ip', None) or 'unknown'}")
	log_action("Break-glass: Master link used", target=payload.get("as") or "", reason=payload.get("reason") or "", link_id=payload["nonce"] + "/alert")
	to = frappe.conf.get("estavo_alert_email")
	if to:
		try:
			from estate_ops import mailsetup

			frappe.sendmail(recipients=[to], sender=mailsetup.sender("alerts"), subject=f"ESTAVO break-glass: Master link used on {frappe.local.site}", message=body.replace("\n", "<br>"), now=True)
		except Exception:
			frappe.log_error(title="Break-glass alert could not be sent", message=body)


@frappe.whitelist(allow_guest=True, methods=["GET"])
def enter(token: str):
	"""GET /api/method/estate_ops.master.enter?token=... : one use, then a desk session as the Master (and the target)."""
	from estate_ops import channel

	try:
		if channel.enforcing() and not channel.on_admin_channel():
			raise MasterLinkInvalid("not on the admin channel")  # a Master link is valid only on the admin channel (spec 4.3)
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
	bind_operator("", "signed link", "link", 8 * 3600)  # no operator behind a link, but the same 8-hour limit
	break_glass_alert(payload)
	if payload.get("as"):
		from frappe.core.doctype.user.user import impersonate

		impersonate(payload["as"], payload["reason"])
		log_action("Impersonate", target=payload["as"], reason=payload["reason"], link_id=payload["nonce"] + "/as")
	frappe.db.commit()
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = "/desk"
