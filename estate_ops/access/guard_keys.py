"""Guard login with one-time keys (browser addendum §3).

A guard sends GATE on WhatsApp (or the office issues a key at the desk), and the key logs them in once on /gate, for
the session length set on their Gate Guard record. Only the key's SHA-256 is stored. Everything here is off until
Estate Settings `guard_key_login_enabled` is on; Gate Guards and the number rule (§3.12) work either way."""

import hashlib
import re
import secrets

import frappe

from estate_ops import services
from frappe.utils import add_to_date, cint, format_datetime, get_datetime, now_datetime, today

from estate_ops.access import qr
from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting
from estate_ops.whatsapp.contacts import normalize_phone

SWITCH = "guard_key_login_enabled"
KEY_PREFIX = "ESTAVO-GATEKEY:"
KEY_MINUTES = 15
DAILY_LIMIT = 3
SESSION_HOURS = {"12 hours": 12, "24 hours": 24, "48 hours": 48, "72 hours": 72, "7 days": 168}
MAX_SESSION_HOURS = 168
DEVICE_LIMIT, IP_LIMIT, BLOCK_SECONDS = 10, 50, 15 * 60
FORMER = "Former guard"
_KEY = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{64}(?![0-9a-fA-F])")

# Exact words of the addendum
RESIDENT_NUMBER = "This number belongs to a resident or landlord."
GUARD_NUMBER = "This number is registered as a guard. The estate office must delist the guard first."
DISABLED = "Your gate access is disabled. Contact the estate office."
ONLY_GATE = "Guards can only use GATE."
HELP_TEXT = "Reply GATE for your one-time gate key."
LIMIT = "You've reached your limit of 3 gate keys. Contact the estate office."
USED = "This key has already been used."
EXPIRED = "This key has expired. Send GATE for a new one."
CANCELLED = "This key was cancelled. Send GATE for a new one."
UNKNOWN = "That key is not recognised."
ON_DUTY = "You're already on duty."
BLOCKED = "Too many wrong keys. Try again in 15 minutes."
PASSWORD_REFUSED = "Guards sign in with a gate key on the gate page."
SHIFT_ENDED = "Your shift session has ended. Send GATE on WhatsApp for a new key."


# -- the switch and who is a guard --------------------------------------------


def enabled(company: str | None) -> bool:
	return bool(company and cint(get_setting(company, SWITCH)))


def any_enabled() -> bool:
	return bool(frappe.db.exists("Estate Settings", {SWITCH: 1}))


def guard_only(user: str) -> bool:
	from estate_ops.portal.landing import AUTOMATIC_ROLES

	return set(frappe.get_roles(user)) - AUTOMATIC_ROLES == {"Security Gate"}


def guard_with_number(phone: str, exclude: str | None = None) -> str | None:
	"""The Gate Guard (not expunged) holding this number, whatever the switch says."""
	key = normalize_phone(phone or "")
	if len(key) < 10:
		return None
	filters = {"phone_key": key, "status": ["!=", FORMER]}
	if exclude:
		filters["name"] = ["!=", exclude]
	return frappe.db.get_value("Gate Guard", filters, "name")


def guard_for_sender(wa_id: str) -> str | None:
	"""For message routing: the guard with this number, only while their estate has key login on."""
	name = guard_with_number(wa_id)
	return name if name and enabled(frappe.db.get_value("Gate Guard", name, "company")) else None


def guard_of_user(user: str) -> str | None:
	return frappe.db.get_value("Gate Guard", {"user": user, "status": ["!=", FORMER]}, "name") if user else None


def label(full_name: str) -> str:
	"""First name and last initial: "Musa A."."""
	parts = (full_name or "").split()
	if not parts:
		return "the gate officer"
	return f"{parts[0]} {parts[-1][0].upper()}." if len(parts) > 1 else parts[0]


# -- the number rule (§3.12): one shared check every route goes through --------


def number_is_resident(phone: str) -> bool:
	from estate_ops.whatsapp.contacts import resolve_active_occupant_row, resolve_owner

	return bool(resolve_active_occupant_row(phone) or resolve_owner(phone))


def refuse_guard_contacts(contacts) -> None:
	"""Raise if any of these Contacts has a guard's number."""
	contacts = [c for c in contacts if c]
	if not contacts or not frappe.db.exists("Gate Guard", {"status": ["!=", FORMER]}):
		return
	numbers = frappe.get_all("Contact Phone", filters={"parent": ["in", contacts], "parenttype": "Contact"}, pluck="phone")
	numbers += [m for m in frappe.get_all("Contact", filters={"name": ["in", contacts]}, pluck="mobile_no") if m]
	if any(guard_with_number(n) for n in numbers):
		frappe.throw(GUARD_NUMBER, title="Guard's number")


def on_unit_validate(doc, method=None):
	current = [r.contact for r in doc.get("occupants") or [] if not r.active_to or str(r.active_to) >= today()]
	refuse_guard_contacts(current + [doc.get("owner_contact")])


def on_building_validate(doc, method=None):
	refuse_guard_contacts([doc.get("owner_contact")])


def on_contact_validate(doc, method=None):
	"""A number changed on someone who already lives in or owns here (a new Contact is checked when it is linked)."""
	if doc.is_new():
		return
	numbers = [r.phone for r in doc.get("phone_nos") or []]
	if not any(guard_with_number(n) for n in numbers):
		return
	if (
		frappe.db.sql(
			"""select 1 from `tabUnit Occupant` where parenttype = 'Unit' and contact = %s
			and (active_to is null or active_to >= %s) limit 1""",
			(doc.name, today()),
		)
		or frappe.db.exists("Unit", {"owner_contact": doc.name})
		or frappe.db.exists("Building", {"owner_contact": doc.name})
	):
		frappe.throw(GUARD_NUMBER, title="Guard's number")


# -- sessions -----------------------------------------------------------------


def _sid_hash(sid: str) -> str:
	return hashlib.sha256((sid or "").encode()).hexdigest()


def session_for_sid(user: str):
	"""The Gate Session (ended or not) of this browser's login, else None."""
	rows = frappe.get_all(
		"Gate Session", filters={"sid_hash": _sid_hash(frappe.session.sid), "user": user},
		fields=["name", "guard", "company", "gate", "ends_on", "ended_on", "end_reason"], order_by="started_on desc", limit=1,
	)
	return rows[0] if rows else None


def current_session_name() -> str | None:
	row = session_for_sid(frappe.session.user)
	return row.name if row and not row.ended_on and get_datetime(row.ends_on) > now_datetime() else None


def active_session(guard: str):
	rows = frappe.get_all(
		"Gate Session", filters={"guard": guard, "ended_on": ["is", "not set"], "ends_on": [">", now_datetime()]},
		fields=["name", "ends_on", "gate"], order_by="ends_on desc", limit=1,
	)
	return rows[0] if rows else None


def end_session(name: str, reason: str, by: str = "", office_reason: str = "", handed_over_to: str = "") -> bool:
	row = frappe.db.get_value("Gate Session", name, ["ended_on", "ends_on"], as_dict=True)
	if not row or row.ended_on:
		return False
	frappe.db.set_value("Gate Session", name, {
		"ended_on": row.ends_on if reason == "Time up" else now_datetime(), "end_reason": reason,
		"ended_by": by, "office_reason": office_reason, "handed_over_to": handed_over_to or None,
	})
	return True


def unused_key(guard: str):
	rows = frappe.get_all(
		"Gate Key", filters={"guard": guard, "status": "Unused", "expires_on": [">", now_datetime()]},
		fields=["name", "expires_on"], order_by="expires_on desc", limit=1,
	)
	return rows[0] if rows else None


def keys_today(guard: str) -> int:
	"""Keys issued since the later of midnight (Lagos) and today's latest limit reset."""
	since = get_datetime(today() + " 00:00:00")
	reset = frappe.db.get_value(
		"Gate Guard Action Log", {"guard": guard, "action": "Reset key limit", "done_on": [">=", since]}, "done_on", order_by="done_on desc"
	)
	return frappe.db.count("Gate Key", {"guard": guard, "issued_on": [">=", reset or since]})


def log_action(guard: str | None, action: str, reason: str = "", details: str = "", by: str | None = None, company: str | None = None):
	frappe.get_doc({
		"doctype": "Gate Guard Action Log", "guard": guard,
		"company": company or (guard and frappe.db.get_value("Gate Guard", guard, "company")),
		"action": action, "reason": (reason or "")[:500], "details": (details or "")[:500],
		"done_by": by or frappe.session.user, "done_on": now_datetime(),
	}).insert(ignore_permissions=True)


@services.job("access_codes")
def expire_due():
	"""Every minute: keys past 15 minutes become Expired, sessions past their end Time up."""
	for name in frappe.get_all("Gate Key", filters={"status": "Unused", "expires_on": ["<=", now_datetime()]}, pluck="name"):
		frappe.db.set_value("Gate Key", name, "status", "Expired")
	for name in frappe.get_all("Gate Session", filters={"ended_on": ["is", "not set"], "ends_on": ["<=", now_datetime()]}, pluck="name"):
		end_session(name, "Time up")
	frappe.db.commit()


# -- issuing a key ------------------------------------------------------------


def refusal(guard) -> str | None:
	"""The first of §3.2 that applies to this Gate Guard, or None."""
	if guard.status != "Active":
		return DISABLED
	session = active_session(guard.name)
	if session:
		return (f"You're logged in at the gate until {_when(session.ends_on)}. "
			"Tap *End shift* first, or wait for your session to end.")
	key = unused_key(guard.name)
	if key:
		return f"You already have a key valid until {_when(key.expires_on)}. Use it, or wait for it to expire."
	if keys_today(guard.name) >= DAILY_LIMIT:
		return LIMIT
	return None


def _when(value) -> str:
	return format_datetime(value, "d MMM, h:mm a")


class KeyMessage(str):
	"""One WhatsApp picture: the key as a QR, with the words as its caption. As a string it is those words, sent
	alone if the picture cannot be."""

	def __new__(cls, text: str, key: str):
		self = super().__new__(cls, text)
		self.caption = text
		self._key = key
		return self

	def png(self) -> bytes:
		return qr.card(KEY_PREFIX + self._key, [("Gate key: use once", "DejaVuSans-Bold.ttf", 30)])


def issue(guard_name: str, via: str, by: str):
	"""(KeyMessage, None) or (None, refusal). A row lock on the Gate Guard means two requests arriving together
	cannot both create a key. Commits."""
	frappe.db.commit()  # so that what is read after the lock is current
	lock_row("Gate Guard", "name", guard_name)
	guard = frappe.get_doc("Gate Guard", guard_name)
	why = refusal(guard)
	if why:
		if via == "WhatsApp GATE":
			log_action(guard.name, "GATE refused", reason=why, by=by, company=guard.company)
		frappe.db.commit()
		return None, why
	key = secrets.token_hex(32)
	issued = now_datetime()
	expires = add_to_date(issued, minutes=KEY_MINUTES)
	frappe.get_doc({
		"doctype": "Gate Key", "guard": guard.name, "company": guard.company, "key_hash": hashlib.sha256(key.encode()).hexdigest(),
		"issued_via": via, "issued_by": by, "issued_on": issued, "expires_on": expires,
		"session_hours": SESSION_HOURS[guard.session_length], "status": "Unused",
	}).insert(ignore_permissions=True)
	number = keys_today(guard.name)
	estate = frappe.db.get_value("Company", guard.company, "company_name") or guard.company
	text = (
		f"{estate} gate login for *{label(guard.full_name)}*\nKey: {key}\n"
		f"Use it on the gate page *by {format_datetime(expires, 'h:mm a')}* ({KEY_MINUTES} minutes). It works *once* and logs you in "
		f"for *{guard.session_length}*. Don't share it. Key {number} of {DAILY_LIMIT}."
	)
	frappe.db.commit()
	return KeyMessage(text, key), None


def handle_message(guard_name: str, message: str):
	"""(matched command, reply parts) for any message from a guard's number: they never reach resident commands."""
	word = (message or "").strip().upper()
	if word == "GATE":
		reply, why = issue(guard_name, "WhatsApp GATE", "system")
		return "GATE", [reply or why]
	if word == "HELP":
		return "HELP", [HELP_TEXT]
	return None, [ONLY_GATE]


# -- redeeming a key ----------------------------------------------------------


def extract_key(pasted: str) -> str | None:
	"""The one 64-character key in whatever was pasted; None if there is none or more than one."""
	found = {m.lower() for m in _KEY.findall(pasted or "")}
	return found.pop() if len(found) == 1 else None


def _counter(kind: str, value: str) -> str:
	return f"estate_ops_gatekey_{kind}:{hashlib.sha256((value or '').encode()).hexdigest()[:24]}"


def _blocked(device: str, ip: str) -> bool:
	return bool(
		(device and cint(frappe.cache.get_value(_counter("device", device))) >= DEVICE_LIMIT)
		or (ip and cint(frappe.cache.get_value(_counter("ip", ip))) >= IP_LIMIT)
	)


def _failed(device: str, ip: str, action: str = "Wrong key", guard: str | None = None):
	company = guard and frappe.db.get_value("Gate Guard", guard, "company")
	log_action(guard, action, details=f"IP {ip or '?'}, device {(device or '?')[:12]}", by="system", company=company)
	for kind, value, limit in (("device", device, DEVICE_LIMIT), ("ip", ip, IP_LIMIT)):
		if not value:
			continue
		cache_key = _counter(kind, value)
		count = cint(frappe.cache.get_value(cache_key)) + 1
		frappe.cache.set_value(cache_key, count, expires_in_sec=BLOCK_SECONDS)
		if count == limit:
			log_action(guard, "Device blocked", details=f"{limit} failures from one {kind} ({ip or '?'})", by="system", company=company)
			alert(company, "Gate: wrong keys blocked", f"{limit} wrong keys from one {kind} (IP {ip or 'unknown'}). It is blocked for 15 minutes.")
	frappe.db.commit()


def alert(company: str | None, subject: str, message: str):
	"""A security alert to the Estate Office. A system alert: it goes whatever the notifications switch says."""
	try:
		recipients = office_emails(company)
		if recipients:
			frappe.sendmail(recipients=recipients, subject=subject, message=frappe.utils.escape_html(message), now=False)
	except Exception:
		frappe.log_error(title="Gate alert email not queued", message=frappe.get_traceback())


def office_emails(company: str | None) -> list:
	for role in ("Estate Office", "System Manager"):
		rows = frappe.db.sql(
			"""select distinct u.name, u.estate_company from `tabUser` u
			join `tabHas Role` r on r.parent = u.name and r.parenttype = 'User'
			where u.enabled = 1 and u.user_type = 'System User' and u.name != 'Administrator' and r.role = %s""",
			role, as_dict=True,
		)
		out = [r.name for r in rows if not company or not r.estate_company or r.estate_company == company]
		if out:
			return out
	return []


def lock_row(doctype: str, fieldname: str, value: str) -> str | None:
	"""Lock one row and return its name. Commit first, and call this before reading anything else: a plain statement,
	so that no earlier read fixes what this transaction sees."""
	rows = frappe.db.sql(f"select name from `tab{doctype}` where `{fieldname}` = %s for update", value)
	return rows[0][0] if rows else None


def _log_in(user: str):
	"""Log this browser in as the guard. Returns the new session id."""
	frappe.flags.gate_key_login = True
	try:
		frappe.local.login_manager.login_as(user)
	finally:
		frappe.flags.gate_key_login = False
	from frappe.sessions import get_csrf_token

	get_csrf_token()  # so that the gate page's requests carry one
	return frappe.session.sid


def _drop_browser_session():
	from frappe.sessions import delete_session

	delete_session(frappe.session.sid, reason="Gate hand-over")


def redeem(pasted: str, device: str, ip: str, user_agent: str = "") -> dict:
	"""Use a key: once, under a row lock. From a browser already logged in it is a hand-over (§3.5)."""
	device = (device or "")[:64]
	if _blocked(device, ip):
		return {"ok": False, "error": BLOCKED}
	key = extract_key(pasted)
	if not key:
		return {"ok": False, "error": "No key was found."}
	frappe.db.commit()
	name = lock_row("Gate Key", "key_hash", hashlib.sha256(key.encode()).hexdigest())
	if not name:
		_failed(device, ip)
		return {"ok": False, "error": UNKNOWN}
	doc = frappe.get_doc("Gate Key", name, for_update=True)
	if doc.status == "Used":
		_failed(device, ip, "Key re-used", doc.guard)
		alert(doc.company, "Gate: a used key was tried again",
			f"A used gate key of {frappe.db.get_value('Gate Guard', doc.guard, 'full_name')} was tried again from IP {ip or 'unknown'}.")
		frappe.db.commit()
		return {"ok": False, "error": USED}
	if doc.status == "Cancelled":
		_failed(device, ip, guard=doc.guard)
		return {"ok": False, "error": CANCELLED}
	if doc.status == "Expired" or get_datetime(doc.expires_on) <= now_datetime():
		doc.db_set("status", "Expired")
		_failed(device, ip, guard=doc.guard)
		return {"ok": False, "error": EXPIRED}

	guard = frappe.get_doc("Gate Guard", doc.guard, for_update=True)
	if guard.status != "Active" or not enabled(guard.company) or not frappe.db.get_value("User", guard.user, "enabled"):
		frappe.db.commit()
		return {"ok": False, "error": DISABLED}

	current = frappe.session.user
	outgoing = session_for_sid(current) if current != "Guest" else None
	if outgoing and (outgoing.ended_on or get_datetime(outgoing.ends_on) <= now_datetime()):
		outgoing = None
	if current == guard.user:
		frappe.db.commit()
		return {"ok": False, "error": ON_DUTY}

	started = now_datetime()
	doc.db_set({"status": "Used", "used_on": started, "used_ip": ip, "used_user_agent": (user_agent or "")[:500]})
	session = frappe.get_doc({
		"doctype": "Gate Session", "guard": guard.name, "company": guard.company, "user": guard.user, "gate_key": doc.name,
		"started_on": started, "ends_on": add_to_date(started, hours=doc.session_hours), "gate": guard.default_gate, "ip": ip,
		"taken_over_from": outgoing.name if outgoing else None,
		"taken_over_from_user": current if current != "Guest" and not outgoing else None,
	}).insert(ignore_permissions=True)
	if outgoing:
		end_session(outgoing.name, "Handed over", by=guard.user, handed_over_to=session.name)
	guard.db_set("last_login_on", started, update_modified=False)
	if current != "Guest":
		_drop_browser_session()
	sid = _log_in(guard.user)
	frappe.db.set_value("Gate Session", session.name, "sid_hash", _sid_hash(sid))
	frappe.db.commit()
	return {"ok": True, "guard": label(guard.full_name), "ends_on": str(session.ends_on), "session": session.name}


# -- enforcing the session on every request -----------------------------------


def _log_out(reason: str):
	form_dict = frappe.local.form_dict
	frappe.local.login_manager.logout()
	frappe.db.commit()
	frappe.set_user("Guest")
	frappe.local.form_dict = form_dict
	if getattr(frappe.local, "cookie_manager", None):
		frappe.local.cookie_manager.set_cookie("estate_shift_ended", "1", max_age=600)


def before_request():
	"""A guard-only login lasts exactly as long as its Gate Session; while key login is on, a password session of a
	guard is ended. Staff and residents are never touched."""
	user = frappe.session.user
	if user == "Guest" or not guard_only(user):
		return
	row = session_for_sid(user)
	if row:
		if row.ended_on:
			return _log_out(row.end_reason)
		if get_datetime(row.ends_on) <= now_datetime():
			end_session(row.name, "Time up")
			return _log_out("Time up")
		if frappe.db.get_value("Gate Guard", row.guard, "status") != "Active":
			end_session(row.name, "Guard disabled")
			return _log_out("Guard disabled")
		return
	company = frappe.db.get_value("User", user, "estate_company")
	if enabled(company) if company else any_enabled():
		_log_out("Password session")


def _is_guard_login_name(name: str) -> str | None:
	user = name and (frappe.db.get_value("User", name, "name") or frappe.db.get_value("User", {"username": name}, "name")
		or frappe.db.get_value("User", {"mobile_no": name}, "name"))
	if not user or not guard_only(user):
		return None
	company = frappe.db.get_value("User", user, "estate_company")
	return user if (enabled(company) if company else any_enabled()) else None


def before_login(login_manager=None):
	"""/login for a guard gets the gate-key message, whatever password was typed: this runs before it is checked."""
	if _is_guard_login_name(frappe.form_dict.get("usr")):
		frappe.throw(PASSWORD_REFUSED, frappe.AuthenticationError)


def on_login(login_manager):
	"""Every other way in (a reset link, an email link) is refused too."""
	if frappe.flags.gate_key_login:
		return
	user = login_manager.user
	if user and guard_only(user):
		company = frappe.db.get_value("User", user, "estate_company")
		if enabled(company) if company else any_enabled():
			frappe.throw(PASSWORD_REFUSED, frappe.AuthenticationError)


def on_logout(login_manager=None):
	user = frappe.session.user
	if user and user != "Guest" and guard_only(user):
		row = session_for_sid(user)
		if row and not row.ended_on:
			end_session(row.name, "End shift", by=user)


# -- the site session must outlast the longest guard session (§5) --------------


def session_expiry_hours() -> float:
	value = frappe.db.get_single_value("System Settings", "session_expiry") or "170:00"
	hours, _, minutes = str(value).partition(":")
	return cint(hours) + cint(minutes) / 60


def on_system_settings_validate(doc, method=None):
	hours, _, _minutes = str(doc.session_expiry or "170:00").partition(":")
	if cint(hours) < MAX_SESSION_HOURS:
		frappe.throw(f"The session expiry must not be below {MAX_SESSION_HOURS} hours, so that a 7-day guard session is not cut short.")


def check_session_expiry():
	"""after_migrate: say so loudly if the site session is shorter than the longest guard session."""
	if session_expiry_hours() < MAX_SESSION_HOURS:
		message = f"System Settings session expiry is below {MAX_SESSION_HOURS} hours: guard sessions would be cut short."
		print("WARNING: " + message)
		frappe.log_error(title="Session expiry too short for guard sessions", message=message)
