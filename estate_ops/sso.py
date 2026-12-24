"""Single sign-on for Flexsource operators (spec 4.4).

The CONSOLE site (`estavo_console` in its config) holds the operator accounts: users with the role "Flexsource Operations Master",
whose login needs 2FA, and it is Frappe's own OAuth 2 / OpenID provider. Every TENANT site has a small client of it, served on the
admin channel only: authorisation code flow with PKCE, a state bound to the browser by a cookie, a nonce, and the ID token checked
(signature, audience, issuer, expiry, nonce, the operator role). A good sign-in becomes a session as the site's own Master user,
carrying the operator's identity; it lasts at most 8 hours. Estate users never use this, and Frappe's social login stays off.

Console side (run through ops/console.py): setup_console, add_operator, operator_otp_uri, operator_reset_link, remove_operator,
register_client. Tenant side: login, callback, revoke_operator."""

import base64
import hashlib
import json
import os
import secrets
import time
from urllib.parse import urlencode

import frappe
import requests

OPERATOR_ROLE = "Flexsource Operations Master"
OPERATOR_TTL = 8 * 3600  # an operator's session on a tenant site (seconds)
STATE_TTL = 600  # a started sign-in must come back within 10 minutes
ADMIN_DOMAIN = "admin.flexsource.internal"
SECRET_DIR = "/run/estavo-secrets"  # the per-site secrets of the stack (read-only mount): <site>.sso-secret
CALLBACK = "/api/method/estate_ops.sso.callback"
SCOPE = "openid all"
STATE_COOKIE = "estavo_sso_state"


# --- the console site -----------------------------------------------------------------------------------------------
def _console_only():
	if not frappe.conf.get("estavo_console"):
		frappe.throw("This runs only on the console site.")


def _ensure_role():
	"""The operator role, with 2FA required for it (Frappe applies 2FA per role)."""
	if not frappe.db.exists("Role", OPERATOR_ROLE):
		frappe.get_doc({"doctype": "Role", "role_name": OPERATOR_ROLE, "desk_access": 1}).insert(ignore_permissions=True)
	frappe.db.set_value("Role", OPERATOR_ROLE, {"two_factor_auth": 1, "desk_access": 1, "home_page": "/console"})


def finish_console_setup() -> dict:
	"""The console does no accounting, so it needs no Company or chart of accounts: the setup wizard is marked complete instead of
	run (it would only add dead accounting data). Country, time zone and currency are set so the desk has its defaults. Without
	this an operator who signs in lands on the wizard and is refused (only Administrator may run it). Idempotent; console only."""
	_console_only()
	frappe.db.set_single_value("System Settings", {"country": "Nigeria", "time_zone": "Africa/Lagos", "language": "en"})
	if frappe.db.exists("Currency", "NGN"):
		frappe.db.set_value("Currency", "NGN", "enabled", 1)
		frappe.db.set_single_value("Global Defaults", {"default_currency": "NGN", "country": "Nigeria"})
	frappe.db.sql("update `tabInstalled Application` set is_setup_complete = 1")
	frappe.db.commit()
	frappe.clear_cache()
	return {"setup_complete": bool(frappe.is_setup_complete())}


def setup_console() -> dict:
	"""The operator role (2FA required for it), its role profile, and the console's own session length. Idempotent."""
	_console_only()
	_ensure_role()
	if not frappe.db.exists("Role Profile", OPERATOR_ROLE):
		frappe.get_doc({"doctype": "Role Profile", "role_profile": OPERATOR_ROLE, "roles": [{"role": OPERATOR_ROLE}]}).insert(ignore_permissions=True)
	frappe.db.set_single_value("System Settings", {"enable_two_factor_auth": 1, "session_expiry": "08:00:00", "login_with_email_link": 0,
	                                               "two_factor_method": "OTP App"})
	frappe.db.commit()
	finish_console_setup()
	return {"role": OPERATOR_ROLE, "two_factor": True, "setup_complete": bool(frappe.is_setup_complete())}


def console_after_migrate():
	"""Every migrate of the console site re-applies its setup (role, 2FA, setup wizard marked complete, landing page), so a rebuilt
	or migrated console never lands an operator on the wizard. Does nothing on tenant sites."""
	if frappe.conf.get("estavo_console"):
		setup_console()


def add_operator(email: str, full_name: str) -> dict:
	"""An operator account on the console: no password (they set one from a reset link, or Gabriel hands them one) and no e-mail sent."""
	_console_only()
	email = (email or "").strip().lower()
	if "@" not in email or email.endswith(".invalid"):
		frappe.throw("A real e-mail address is needed.")
	if frappe.db.exists("User", email):
		user = frappe.get_doc("User", email)
		if OPERATOR_ROLE not in {r.role for r in user.roles}:
			user.add_roles(OPERATOR_ROLE)
		user.enabled = 1
		user.save(ignore_permissions=True)
		return {"user": email, "created": False}
	first, _, last = (full_name or email).partition(" ")
	user = frappe.get_doc({"doctype": "User", "email": email, "first_name": first, "last_name": last, "user_type": "System User",
	                       "send_welcome_email": 0, "enabled": 1})
	user.append("role_profiles", {"role_profile": OPERATOR_ROLE})
	user.flags.ignore_permissions = True
	user.insert()
	frappe.db.commit()
	return {"user": email, "created": True}


def operator_otp_uri(email: str) -> str:
	"""The authenticator-app setup URI for an operator. Printed only to Gabriel's own terminal by `ops/console.py operator-2fa`."""
	_console_only()
	import pyotp
	from frappe.twofactor import get_otpsecret_for_

	uri = pyotp.TOTP(get_otpsecret_for_(email)).provisioning_uri(name=email, issuer_name="ESTAVO Operators")
	# Frappe e-mails a QR code on a user's first login until it has seen the authenticator work (`<user>_otplogin`). The URI is handed
	# over here directly, so there is nothing to e-mail: the console has no outgoing mail and must not need it.
	from frappe.twofactor import set_default as set_2fa_default  # Frappe keeps its 2FA flags under their own parent, "__2fa"

	set_2fa_default(email + "_otplogin", 1)
	frappe.db.commit()
	return uri


def operator_reset_link(email: str) -> str:
	_console_only()
	return frappe.get_doc("User", email)._reset_password(send_email=False)


def remove_operator(email: str) -> dict:
	"""Central removal: the account is disabled and loses the role, so no new sign-in can succeed anywhere. (ops/console.py then ends
	their open sessions on every tenant site with revoke_operator.)"""
	_console_only()
	if not frappe.db.exists("User", email):
		frappe.throw(f"No operator {email}.")
	user = frappe.get_doc("User", email)
	user.enabled = 0
	user.set("role_profiles", [r for r in user.role_profiles if r.role_profile != OPERATOR_ROLE])  # the role comes back through its profile
	user.set("roles", [r for r in user.roles if r.role != OPERATOR_ROLE])
	user.save(ignore_permissions=True)
	from frappe.sessions import clear_sessions

	clear_sessions(email, force=True)  # their console sessions
	frappe.db.commit()
	return {"user": email, "enabled": False}


def register_client(site_name: str, secret_file: str, redirect_uris: list) -> dict:
	"""The OAuth client of one tenant site on the console. Its secret is read from a file (made by ops/console.py, mode 640); it is
	never an argument and never printed."""
	_console_only()
	with open(secret_file) as f:
		secret = f.read().strip()
	if len(secret) < 32:
		frappe.throw("The client secret file is empty or too short.")
	fields = {"app_name": f"ESTAVO {site_name}", "client_secret": secret, "scopes": SCOPE, "redirect_uris": "\n".join(redirect_uris),
	          "default_redirect_uri": redirect_uris[0], "grant_type": "Authorization Code", "response_type": "Code", "skip_authorization": 1}
	_ensure_role()
	existing = frappe.db.get_value("OAuth Client", {"client_id": site_name})
	doc = frappe.get_doc("OAuth Client", existing) if existing else frappe.new_doc("OAuth Client")
	doc.update(fields)
	doc.set("allowed_roles", [])
	doc.append("allowed_roles", {"role": OPERATOR_ROLE})
	if existing:
		doc.save(ignore_permissions=True)
	else:
		doc.insert(ignore_permissions=True, set_name=site_name)  # Frappe takes client_id from the name: name it after the site
	frappe.db.commit()
	return {"client_id": site_name, "redirect_uris": redirect_uris, "created": not existing}


# --- a tenant site: the client -----------------------------------------------------------------------------------------
def _config() -> dict | None:
	"""The client's settings, or None when SSO is not set up on this site."""
	if not frappe.conf.get("estavo_sso_enabled"):
		return None
	console = (frappe.conf.get("estavo_console_url") or "").rstrip("/")
	internal = frappe.conf.get("estavo_console_internal") or {}
	path = frappe.conf.get("estavo_sso_secret_file") or os.path.join(SECRET_DIR, f"{frappe.local.site}.sso-secret")
	try:
		with open(path) as f:
			secret = f.read().strip()
	except OSError:
		return None
	if not (console and internal.get("url") and internal.get("site") and secret):
		return None
	return {"client_id": frappe.local.site, "secret": secret, "console": console, "internal": internal["url"].rstrip("/"),
	        "console_site": internal["site"]}


def _refuse(reason: str):
	"""The same answer as a link that does not exist; the reason goes to the log, never to the visitor."""
	from estate_ops import channel

	channel.logger("estavo_sso").warning("sign-in refused: %s", reason)
	frappe.local.response["http_status_code"] = 404
	frappe.local.response["message"] = "Not found"
	_clear_state_cookie()


def _clear_state_cookie():
	try:
		frappe.local.cookie_manager.delete_cookie(STATE_COOKIE)
	except Exception:
		pass


def _b64(raw: bytes) -> str:
	return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _host_ok(host: str) -> bool:
	return bool(host) and host.split(":")[0].lower().endswith("." + ADMIN_DOMAIN)


def _redirect_uri() -> str:
	return f"https://{frappe.request.host}{CALLBACK}"


@frappe.whitelist(allow_guest=True, methods=["GET"])
def login():
	"""Start a sign-in: only on the admin channel, only where SSO is set up."""
	from estate_ops import channel

	cfg = _config()
	if not cfg or not channel.on_admin_channel() or not _host_ok(frappe.request.host):
		return _refuse("login not available here")
	state, nonce, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48)
	redirect_uri = _redirect_uri()
	frappe.cache.set_value(f"estavo_sso:{state}", {"nonce": nonce, "verifier": verifier, "redirect_uri": redirect_uri}, expires_in_sec=STATE_TTL)
	query = urlencode({"response_type": "code", "client_id": cfg["client_id"], "redirect_uri": redirect_uri, "scope": SCOPE, "state": state,
	                   "nonce": nonce, "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()), "code_challenge_method": "S256"})
	frappe.local.cookie_manager.set_cookie(STATE_COOKIE, state, secure=True, httponly=True, samesite="Lax", max_age=STATE_TTL)
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = f"{cfg['console']}/api/method/frappe.integrations.oauth2.authorize?{query}"


def _exchange(cfg: dict, code: str, pending: dict) -> dict:
	"""Server to server, on the internal network: the code (with its PKCE verifier) for the tokens."""
	r = requests.post(f"{cfg['internal']}/api/method/frappe.integrations.oauth2.get_token", timeout=15,
	                  headers={"X-Frappe-Site-Name": cfg["console_site"]},
	                  data={"grant_type": "authorization_code", "code": code, "redirect_uri": pending["redirect_uri"],
	                        "client_id": cfg["client_id"], "client_secret": cfg["secret"], "code_verifier": pending["verifier"]})
	r.raise_for_status()
	return r.json()


def _verify_id_token(cfg: dict, id_token: str, nonce: str) -> dict:
	import jwt

	claims = jwt.decode(id_token, cfg["secret"], algorithms=["HS256"], audience=cfg["client_id"], leeway=30,
	                    options={"require": ["exp", "iat", "aud"]})
	if claims.get("nonce") != nonce:
		raise ValueError("nonce does not match")
	# Frappe sets `iss` to the URL of the request that asked for the token: the internal address this client called
	if claims.get("iss") and claims["iss"].rstrip("/") != cfg["internal"]:
		raise ValueError(f"issuer does not match (got {str(claims['iss'])[:80]})")
	return claims


@frappe.whitelist(allow_guest=True, methods=["GET"])
def callback(code=None, state=None, error=None):
	from estate_ops import channel, master

	cfg = _config()
	if not cfg or not channel.on_admin_channel() or not _host_ok(frappe.request.host):
		return _refuse("callback not available here")
	cookie = frappe.request.cookies.get(STATE_COOKIE)
	pending = frappe.cache.get_value(f"estavo_sso:{state}") if state else None
	if state:
		frappe.cache.delete_value(f"estavo_sso:{state}")  # one use, whatever follows
	if error or not code or not state or not pending or not cookie or not secrets.compare_digest(cookie, state):
		return _refuse("no matching sign-in in progress" if not error else f"the console answered {error}")
	try:
		tokens = _exchange(cfg, code, pending)
		claims = _verify_id_token(cfg, tokens.get("id_token") or "", pending["nonce"])
	except Exception as e:  # a bad code, a wrong signature, an expired token, a console that is down: all the same to the visitor
		return _refuse(f"{type(e).__name__}: {e}")
	email = (claims.get("email") or "").strip().lower()
	if not email or OPERATOR_ROLE not in (claims.get("roles") or []):
		return _refuse(f"{email or 'a user'} is not a Flexsource operator")
	master.ensure_master_user()
	frappe.flags.estavo_master_link = True  # the same gate as the signed link: the Master user, never by password
	frappe.local.login_manager.login_as(master.MASTER_USER)
	master.bind_operator(email, claims.get("name") or email, "sso", OPERATOR_TTL)
	master.log_action("SSO sign-in", target=email, reason="Flexsource operator signed in by single sign-on")
	frappe.db.commit()
	_clear_state_cookie()
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = "/desk"


def revoke_operator(email: str, reason: str = "") -> dict:
	"""End every open session of this operator on this site (run by ops/console.py through bench, never over the network)."""
	from frappe.sessions import delete_session

	from estate_ops import master

	email = (email or "").strip().lower()
	ended = 0
	for sid, data in frappe.db.sql("select sid, sessiondata from tabSessions where user = %s", master.MASTER_USER):
		try:
			who = (json.loads(data) if isinstance(data, str) else data or {}).get("estavo_operator", {}).get("email")
		except (ValueError, AttributeError):
			who = None
		if who == email:
			delete_session(sid_hash=sid, user=master.MASTER_USER, reason="Operator access revoked")  # the table holds the hashed id
			ended += 1
	master.log_action("Operator revoked", target=email, reason=reason or "operator access revoked", details=json.dumps({"sessions_ended": ended}))
	frappe.db.commit()
	return {"operator": email, "sessions_ended": ended}
