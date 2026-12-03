"""Failed password, magic, pay and issue links, written to Activity Log (Login / Failed).

Nothing here changes what the visitor sees: every entry point records and then lets the
original code answer. No token, key or part of a link is ever written to a log. To tell an
expired or used one-time key from an unknown one, Link Trace keeps a keyed one-way hash of
it for RETENTION_DAYS.

Per address at most ROWS_PER_IP_PER_HOUR rows are written; further attempts are only
counted (the count is noted on that address's last row). More than the threshold from one
address or for one user within an hour: one email to the System Managers."""

import hashlib
import hmac

import frappe
from frappe.utils import add_to_date, escape_html, now_datetime

ROWS_PER_IP_PER_HOUR = 20
ALERTS_PER_HOUR = 5
DEFAULT_THRESHOLD = 10
RETENTION_DAYS = 30
WINDOW = 3600

WHATSAPP_LOGIN = "WhatsApp LOGIN"
WHATSAPP_RESET = "WhatsApp RESET"
LOGIN_LINK = "Login link"
PASSWORD_RESET = "Password reset"

OPENED = "Opened"
SUBMITTED = "Submitted"


def _safely(fn):
	"""Logging must never change or break what the visitor gets. The error note carries only
	the exception's type: a traceback could hold the key."""

	def wrapper(*args, **kwargs):
		try:
			return fn(*args, **kwargs)
		except Exception as e:
			try:
				frappe.db.rollback()
				frappe.log_error(title="Failed-link logging error", message=f"{fn.__name__}: {type(e).__name__}")
				frappe.db.commit()
			except Exception:
				pass
			return None

	return wrapper


# --- one-time key traces -------------------------------------------------------------


def _fingerprint(key: str) -> str:
	secret = (frappe.local.conf.get("encryption_key") or frappe.local.conf.get("db_name") or "estate").encode() + b"/link-trace"
	return hmac.new(secret, key.encode(), hashlib.sha256).hexdigest()


def _trace_of(key: str):
	return frappe.db.get_value("Link Trace", _fingerprint(key), ["kind", "user", "used_on"], as_dict=True)


def _save_trace(key: str, kind: str, user: str, used: bool = False):
	name = _fingerprint(key)
	if frappe.db.exists("Link Trace", name):
		if used:
			frappe.db.set_value("Link Trace", name, "used_on", now_datetime())
		return
	frappe.get_doc(
		{"doctype": "Link Trace", "key_hash": name, "kind": kind, "user": user, "used_on": now_datetime() if used else None}
	).insert(ignore_permissions=True)


def remember(key: str, kind: str, user: str):
	"""Called when estate_ops issues a WhatsApp link. Committed by the caller's request. A fault
	here must not stop the link going out, nor roll back the caller's work."""
	try:
		_save_trace(key, kind, user)
	except Exception as e:
		frappe.log_error(title="Failed-link logging error", message=f"remember: {type(e).__name__}")


def purge_old_traces():
	frappe.db.delete("Link Trace", {"creation": ["<", add_to_date(now_datetime(), days=-RETENTION_DAYS)]})


# --- recording -----------------------------------------------------------------------


def threshold() -> int:
	values = [int(v) for v in frappe.get_all("Estate Settings", pluck="failed_link_alert_threshold") if v]
	return min(values) if values else DEFAULT_THRESHOLD


def _count(key: str) -> int:
	cache_key = frappe.cache.make_key(f"estate_linkfail:{key}")
	frappe.cache.set(cache_key, 0, ex=WINDOW, nx=True)
	return frappe.cache.incrby(cache_key, 1)


def _user_agent() -> str:
	return (frappe.get_request_header("User-Agent") or "")[:500] if frappe.request else ""


@_safely
def record(subject: str, user: str | None = None, how: str = OPENED):
	# request_ip is what the trusted proxy set (docs/real-client-ip.md in estate-erp).
	ip = getattr(frappe.local, "request_ip", None) or ""
	user = user if user and frappe.db.exists("User", user) else ""
	from_ip = _count(f"ip:{ip}")
	last_row = f"estate_linkfail_row:{ip}"
	if from_ip <= ROWS_PER_IP_PER_HOUR:
		row = frappe.get_doc(
			{
				"doctype": "Activity Log", "operation": "Login", "status": "Failed", "subject": subject,
				# "" (not None) so the field's "current user" default does not apply.
				"user": user, "content": how, "estate_user_agent": escape_html(_user_agent()),
			}
		)
		row.insert(ignore_permissions=True, ignore_links=True)
		# Activity Log fills these from the session/request; say exactly what is known.
		row.db_set({"ip_address": ip, "full_name": frappe.utils.get_fullname(user) if user else ""}, update_modified=False)
		frappe.cache.set_value(last_row, row.name, expires_in_sec=WINDOW)
	else:
		name = frappe.cache.get_value(last_row)
		if name:
			note = f"{from_ip - ROWS_PER_IP_PER_HOUR} further failed attempt(s) from this address were counted but not logged."
			frappe.db.set_value("Activity Log", name, "content", note, update_modified=False)
	_alert_if_burst("address", ip, from_ip, subject)
	if user:
		_alert_if_burst("user", user, _count(f"user:{user.lower()}"), subject)
	frappe.db.commit()


def _alert_if_burst(what: str, who: str, count: int, latest: str):
	"""One email per address or user per hour, and at most ALERTS_PER_HOUR in all. A staff
	alert, so it is sent whether or not the notifications switch is on."""
	limit = threshold()
	if not who or count <= limit:
		return
	flag = frappe.cache.make_key(f"estate_linkfail_alerted:{what}:{who.lower()}")
	if not frappe.cache.set(flag, 1, ex=WINDOW, nx=True):
		return
	if _count("alerts") > ALERTS_PER_HOUR:
		return
	from estate_ops.payments import gateway

	body = (
		f"<p>More than {limit} failed link attempts within an hour for one {what}: <b>{escape_html(who)}</b>.</p>"
		f"<p>Latest: {escape_html(latest)}.</p>"
		"<p>See Activity Log, operation Login, status Failed. No link or key is stored. "
		"One alert is sent per address or user per hour.</p>"
	)
	gateway.email_system_managers(None, f"Failed link attempts: {what} {who}", body)


# --- password and login links --------------------------------------------------------


@_safely
def check_password_key(key: str, how: str):
	"""Records the failure, if any, and returns the user a still-valid key belongs to."""
	from frappe.core.doctype.user.user import _get_user_for_update_password

	result = _get_user_for_update_password(key, None)
	if not result.get("message"):
		return result.get("user")
	trace = _trace_of(key)
	whatsapp = bool(trace) and trace.kind == WHATSAPP_RESET
	user = result.get("user") or (trace.user if trace else None)
	if result.get("user"):
		subject = "Expired WhatsApp RESET link" if whatsapp else "Expired password reset link used"
	elif trace and trace.used_on:
		subject = "Already-used WhatsApp RESET link" if whatsapp else "Already-used password reset link"
	else:
		subject = "Invalid password reset link"
	record(subject, user, how)
	return None


@_safely
def check_login_key(key: str):
	email = frappe.cache.get_value(f"one_time_login_key:{key}")
	if email:
		return email
	trace = _trace_of(key)
	if not trace:
		record("Invalid or expired login link")
		return None
	name = "WhatsApp LOGIN link" if trace.kind == WHATSAPP_LOGIN else "login link"
	record(f"Already-used {name}" if trace.used_on else f"Expired {name}", trace.user)
	return None


@_safely
def mark_used(key: str, kind: str, user: str):
	_save_trace(key, kind, user, used=True)
	frappe.db.commit()


def before_request():
	"""Opening a set-password link only serves a static form, so the key is checked here."""
	request = getattr(frappe.local, "request", None)
	if not request or request.method != "GET" or request.path.rstrip("/") not in ("/update-password", "/update_password"):
		return
	key = request.args.get("key")
	if key:
		check_password_key(key, OPENED)


@frappe.whitelist(allow_guest=True, methods=["POST"])
def update_password(new_password: str, logout_all_sessions: int = 0, key: str | None = None, old_password: str | None = None):
	"""Core's update_password, with failed and used keys noted. Wired in hooks.override_whitelisted_methods."""
	from frappe.core.doctype.user.user import update_password as core_update_password

	user = check_password_key(key, SUBMITTED) if key else None
	out = core_update_password(new_password=new_password, logout_all_sessions=logout_all_sessions, key=key, old_password=old_password)
	if key and user and frappe.local.response.get("http_status_code") != 410:
		mark_used(key, PASSWORD_RESET, user)
	return out


@frappe.whitelist(allow_guest=True, methods=["GET"])
def login_via_key(key: str):
	"""Core's login_via_key (WhatsApp LOGIN and email login links), with failures noted."""
	from frappe.www.login import login_via_key as core_login_via_key

	email = check_login_key(key)
	try:
		return core_login_via_key(key=key)
	finally:
		# The key is single-use: once it is gone from the cache it has been spent.
		if email and not frappe.cache.get_value(f"one_time_login_key:{key}"):
			mark_used(key, LOGIN_LINK, email)


# --- pay and issue links -------------------------------------------------------------


@_safely
def pay_link(token: str | None, how: str = OPENED):
	from estate_ops.portal import paylink

	if not token:
		return
	_who, state = paylink.read_token(token)
	if state == "ok":
		return
	opened = paylink._open(token)  # None unless the signature is ours
	subject = "Expired pay link" if state == "expired" else "Invalid pay link" if opened else "Tampered pay link"
	user = None
	if opened:
		users = frappe.get_all("Portal User", filters={"parenttype": "Customer", "parent": opened[0]}, pluck="user")
		user = users[0] if len(users) == 1 else None
	record(subject, user, how)


@_safely
def issue_link(token: str | None, how: str = OPENED):
	from estate_ops.portal import issuelink

	if not token:
		return
	_issue, state = issuelink.read_token(token)
	if state == "ok":
		return
	name = issuelink.signed_issue(token)
	subject = "Expired issue link" if state == "expired" else "Invalid issue link" if name else "Tampered issue link"
	contact = frappe.db.get_value("Issue", name, "contact") if name else None
	record(subject, frappe.db.get_value("Contact", contact, "user") if contact else None, how)
