#!/usr/bin/env python3
"""The ops runner: what the console's actions go through (spec 4.2, console v2). A small service on the ops host, run as the ops user.

    ops/runner.py serve                    listen on ~/estavo-stack/run/runner.sock (mode 600) until stopped (cron starts it: see A10)
    ops/runner.py status                   is a runner answering on the socket
    ops/runner.py init-key                 make the signing key ~/estavo-stack/secrets/runner/runner.key (mode 600; never printed)
    ops/runner.py check-token              this hour's credential for check_stack's question to the console (derived from the key; the key is never printed)
    ops/runner.py call ACTION --args JSON --operator EMAIL [--confirm TOKEN] [--code-checked]    what the console does, from the shell (to test)

It takes only an allow-list of NAMED actions with typed arguments (no shell, no free text beyond the fields each action names) and runs the matching
`ops/` command, which opens its own key as always (the licence key only through ops/license.py). Every request is signed (HMAC-SHA256 with the shared
key, within 60 seconds), and the key is mounted only in the console's own container, so only the console site can ask. A request must also name the console
site and carry the operator and a digest of their session; the confirmation is tied to that session. An action that resets a person's sign-in (NEEDS_CODE)
is confirmed only when the console says it has checked the operator's own current two-factor code. An action is asked twice: the first call returns a PREVIEW (the exact
command it would run, and a confirmation token); only a second call with that token, within 5 minutes and for the same arguments, runs it. One action
runs at a time. Every request, refused or run, is appended to ~/estavo-stack/master-actions.jsonl (who, what, the arguments with sensitive values
masked, the result). The runner never returns or logs a secret: an action whose command prints one is not on the list.

Slice 1 of console v2 (this file): platform settings, a backup now, a WhatsApp usage preview, the alert acknowledgement and a staff two-factor reset.
Licence, payment, WhatsApp-number and module actions follow."""
import argparse
import datetime as dt
import hashlib
import hmac
import json
import os
import pathlib
import re
import secrets
import socket
import socketserver
import subprocess
import sys
import threading
import time

REPO = pathlib.Path(__file__).resolve().parents[1]
STACK = pathlib.Path(os.environ.get("ESTAVO_STACK", pathlib.Path.home() / "estavo-stack"))
SOCKET = STACK / "run/runner.sock"
KEY_FILE = STACK / "secrets/runner/runner.key"   # its own folder: mounted into the console container ONLY (never the shared tenant backend)
LOG = STACK / "master-actions.jsonl"
MAX_REQUEST = 64 * 1024
SKEW = 60          # seconds a signed request stays valid
CONFIRM_TTL = 300  # seconds a confirmation token stays valid
TIMEOUT = 1800     # seconds an action may run

sys.path.insert(0, str(REPO / "ops"))
sys.path.insert(0, str(REPO))
WABA_OWNERS = ("flexsource", "estate")  # the same as registry.WABA_OWNERS (a test holds them together)

SETTING_KEYS = ("vat_registered", "prices_include_vat", "vat_rate", "flexsource_tax_id", "bank_name", "bank_account_name", "bank_account_number",
                "wa_rate_utility", "wa_rate_authentication", "wa_rate_marketing", "wa_rate_service", "usd_ngn_rate")
MASKED = {"flexsource_tax_id", "bank_account_number"}  # shown masked in the log: the value is in the ledger, the log is only a trail


class Refused(Exception):
	pass


# -- argument validators: each returns the clean value or raises Refused -------------------------------------------------------------------
def tenants_known() -> list:
	import registry

	return sorted(registry.load())


def v_tenant(extra=()):
	def check(v):
		if not isinstance(v, str) or v not in (*tenants_known(), *extra):
			raise Refused(f"unknown tenant {v!r}")
		return v
	return check


def v_text(low, high):
	def check(v):
		v = " ".join(str(v).split())
		if not low <= len(v) <= high or any(ord(c) < 32 for c in v):
			raise Refused(f"between {low} and {high} characters, no control characters")
		return v
	return check


def v_choice(*options):
	def check(v):
		if v not in options:
			raise Refused(f"one of {', '.join(options)}")
		return v
	return check


def v_date(v):
	try:
		return dt.date.fromisoformat(str(v)).isoformat()
	except ValueError:
		raise Refused("a date YYYY-MM-DD") from None


def v_period(v):
	if not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", str(v)):
		raise Refused("a month YYYY-MM")
	return str(v)


def v_email(v):
	if not re.fullmatch(r"[^@\s]{1,64}@[^@\s]{1,120}\.[A-Za-z]{2,}", str(v)):
		raise Refused("an e-mail address")
	return str(v)


def v_int(low, high):
	def check(v):
		try:
			n = int(v)
		except (TypeError, ValueError):
			raise Refused("a whole number") from None
		if not low <= n <= high:
			raise Refused(f"between {low} and {high}")
		return n
	return check


def optional(check):
	def inner(v):
		return None if v in (None, "") else check(v)
	return inner


# -- the allow-list ----------------------------------------------------------------------------------------------------------------------------
# name -> (description, risk, {argument: validator}, required arguments, argv builder(args, operator) -> [script, ...]). Nothing else can be run.
ACTIONS = {
	"platform_settings": ("Show Flexsource's platform settings in force and their history", "read", {}, (), lambda a, op: ["tenant.py", "platform-settings", "--plain"]),
	"platform_setting": (
		"Change one platform setting (VAT, bank details, WhatsApp rates, the dollar exchange rate): dated, append-only, with who and why", "changes the ledger's settings",
		{"key": v_choice(*SETTING_KEYS), "value": v_text(1, 120), "reason": v_text(3, 200), "effective": optional(v_date)}, ("key", "value", "reason"),
		lambda a, op: ["tenant.py", "platform-setting", a["key"], a["value"], "--reason", a["reason"], "--by", op, *(["--effective", a["effective"]] if a.get("effective") else [])]),
	"backup_run": (
		"Back up a tenant, the console or the hooks ledger now", "writes an encrypted backup",
		{"name": lambda v: v_tenant(("console", "hooks"))(v)}, ("name",), lambda a, op: ["backup.py", "run", a["name"]]),
	"wa_usage": (
		"Show a tenant's WhatsApp usage for a month and what it costs (posts nothing)", "read",
		{"tenant": v_tenant(), "period": v_period}, ("tenant", "period"), lambda a, op: ["tenant.py", "wa-usage", a["tenant"], a["period"]]),
	"alert_ack": (
		"Acknowledge a payment alert with a note", "closes an alert",
		{"number": v_int(1, 10**9), "note": v_text(3, 200)}, ("number", "note"), lambda a, op: ["tenant.py", "payment-alerts", "--ack", str(a["number"]), "--note", f"{a['note']} (console: {op})"]),
	"staff_2fa_reset": (
		"Reset one staff member's authenticator after the identity checks (A11): e-mails the person and the Estate Presidents, logged", "resets a person's sign-in",
		{"tenant": v_tenant(), "email": v_email, "reason": v_text(5, 200)}, ("tenant", "email", "reason"),
		lambda a, op: ["tenant.py", "staff-2fa-reset", a["tenant"], "--email", a["email"], "--reason", f"{a['reason']} (console: {op})"]),
}


def v_pattern(rx, what):
	def check(v):
		if not re.fullmatch(rx, str(v)):
			raise Refused(what)
		return str(v)
	return check


def v_terms(v):
	"""NAME=VALUE pairs for a plan's licence terms, separated by commas: only letters, digits, underscores and dots, nothing a shell or an option could use."""
	pairs = [p for p in str(v).replace(" ", "").split(",") if p]
	if not pairs or not all(re.fullmatch(r"[a-z_]{3,40}=[0-9.]{1,12}", p) for p in pairs):
		raise Refused("terms like unit_price=500,sweep_cap_percent=10")
	return ",".join(pairs)


def v_keys(v):
	"""Feature keys (spec 8.3): letters and underscores, comma separated, each a real feature."""
	from estate_ops.feature_list import FEATURES

	keys = [k for k in str(v).replace(" ", "").split(",") if k]
	if not keys or any(k not in FEATURES for k in keys):
		raise Refused("feature keys from the release's list (ops/features.py list), separated by commas")
	return ",".join(keys)


def staging(tenant: str) -> bool:
	import registry

	return bool(registry.load()[tenant].get("staging"))


def confirm_words(*parts) -> str:
	return " ".join(str(p) for p in parts)


def cross_check(action: str, args: dict):
	"""Rules that need several arguments together. A REAL client's licence, payment environment or entitlements change only when the operator types the exact words
	(the tenant, what and for how long): the console's form of 'Gabriel names tenant, mode and period' (CLAUDE.md). A staging tenant needs no words."""
	if action == "licence_issue":
		kind, period = args["kind"], args.get("period")
		if kind in ("demo", "term") and not period:
			raise Refused("a demo or a term licence needs its period")
		if not staging(args["tenant"]) and args.get("confirm_text") != confirm_words(args["tenant"], kind, period or "none"):
			raise Refused(f"a real client's licence needs the words: {confirm_words(args['tenant'], kind, period or 'none')}")
	elif action == "licence_renew":
		if not staging(args["tenant"]) and args.get("confirm_text") != confirm_words(args["tenant"], "renew", args["years"]):
			raise Refused(f"a real client's licence needs the words: {confirm_words(args['tenant'], 'renew', args['years'])}")
	elif action == "paystack_environment":
		if args["environment"] == "live" and args.get("confirm_text") != confirm_words("LIVE", args["tenant"]):
			raise Refused(f"going live needs the words: {confirm_words('LIVE', args['tenant'])} (after the Paystack KYC, and only when Gabriel has named the client)")
	elif action == "features_change":
		if not staging(args["tenant"]) and args.get("confirm_text") != confirm_words(args["tenant"], args["change"]):
			raise Refused(f"a real client's entitlements need the words: {confirm_words(args['tenant'], args['change'])}")


ACTIONS.update({
	"licence_show": ("Show a client's licence (what is installed and every one issued)", "read", {"tenant": v_tenant()}, ("tenant",), lambda a, op: ["license.py", "show", a["tenant"]]),
	"licence_issue": (
		"Issue a licence: a demo (1 to 3 months), a term (1 to 5 years), a perpetual one, or a plan (flow, annual, perpetual) with its units and terms", "signs a licence",
		{"tenant": v_tenant(), "kind": v_choice("demo", "term", "perpetual", "flow", "annual", "perpetual_plan"), "period": optional(v_int(1, 5)), "units": optional(v_int(1, 100000)),
		 "terms": optional(v_terms), "grace_weeks": optional(v_int(1, 4)), "confirm_text": optional(v_text(3, 120))}, ("tenant", "kind"),
		lambda a, op: licence_issue_argv(a, op)),
	"licence_renew": (
		"Renew a licence for 1 to 5 years", "signs a licence",
		{"tenant": v_tenant(), "years": v_int(1, 5), "grace_weeks": optional(v_int(1, 4)), "confirm_text": optional(v_text(3, 120))}, ("tenant", "years"),
		lambda a, op: ["license.py", "renew", a["tenant"], "--years", str(a["years"]), *(["--grace-weeks", str(a["grace_weeks"])] if a.get("grace_weeks") is not None else []), "--confirm", "--requested-by", op]),
	"paystack_environment": (
		"Switch a client's payments between test and live (live needs the KYC and the words LIVE <client>)", "changes where payments go",
		{"tenant": v_tenant(), "environment": v_choice("test", "live"), "confirm_text": optional(v_text(3, 120))}, ("tenant", "environment"),
		lambda a, op: ["tenant.py", "paystack-environment", a["tenant"], a["environment"], "--confirm", "--requested-by", op]),
	"whatsapp_assign": (
		"Assign a WhatsApp number to a client", "assigns a number",
		{"tenant": v_tenant(), "phone_number_id": v_pattern(r"\d{6,20}", "Meta's phone number id (digits)"), "phone_number": v_pattern(r"\+\d{8,15}", "the number with its country code, like +2347000000000"),
		 "waba": v_choice(*WABA_OWNERS), "waba_id": optional(v_pattern(r"\d{6,20}", "the WABA id (digits)")), "kind": v_choice("customer", "test_number", "staging_real_number", "reassign"), "reason": v_text(3, 200)},
		("tenant", "phone_number_id", "phone_number", "waba", "kind", "reason"), lambda a, op: whatsapp_assign_argv(a, op)),
	"whatsapp_release": (
		"Release a client's WhatsApp number", "frees a number",
		{"tenant": v_tenant(), "reason": v_text(3, 200)}, ("tenant", "reason"), lambda a, op: ["tenant.py", "whatsapp-release", a["tenant"], "--requested-by", op, "--reason", a["reason"]]),
	"whatsapp_transfer": (
		"Move a WhatsApp number from one client to another", "moves a number",
		{"tenant": v_tenant(), "to": v_tenant(), "reason": v_text(3, 200)}, ("tenant", "to", "reason"), lambda a, op: ["tenant.py", "whatsapp-transfer", a["tenant"], a["to"], "--requested-by", op, "--reason", a["reason"]]),
	"features_show": ("Show a client's entitlements (the registry's and what the site verifies)", "read", {"tenant": v_tenant()}, ("tenant",), lambda a, op: ["features.py", "show", a["tenant"]]),
	"features_change": (
		"Grant or revoke features for a client (the data is kept; granting again resumes)", "changes what a client may use",
		{"tenant": v_tenant(), "change": v_choice("grant", "revoke"), "keys": v_keys, "confirm_text": optional(v_text(3, 120))}, ("tenant", "change", "keys"),
		lambda a, op: ["features.py", a["change"], a["tenant"], *a["keys"].split(","), "--confirm", "--requested-by", op]),
	"new_client": (
		"Make a new client: its registry file (a real client, on Paystack test, no licence, no WhatsApp number) and its site", "makes a site",
		{"id": v_pattern(r"[a-z][a-z0-9-]{2,30}", "a lower-case id of letters, digits and hyphens"), "name": v_text(3, 80), "code": v_pattern(r"[A-Z]{3,4}", "3 or 4 capital letters"),
		 "type": v_choice("estate", "rental"), "site": v_pattern(r"[a-z0-9][a-z0-9.-]{3,80}\.[a-z]{2,}", "a host name like client.flexsourceltd.com")},
		("id", "name", "code", "type", "site"),
		lambda a, op: ["tenant.py", "new-client", a["id"], "--name", a["name"], "--code", a["code"], "--type", a["type"], "--site", a["site"], "--requested-by", op, "--provision"]),
})


def licence_issue_argv(a: dict, op: str) -> list:
	"""ops/license.py issue ..., always with --confirm and the operator's name (a staging tenant ignores them; a real client's licence needs them)."""
	kind, argv = a["kind"], ["license.py", "issue", a["tenant"]]
	if kind in ("demo", "term", "perpetual"):
		argv += ["--mode", kind] + (["--months" if kind == "demo" else "--years", str(a["period"])] if kind != "perpetual" else [])
	else:
		argv += ["--plan", "perpetual" if kind == "perpetual_plan" else kind, "--licensed-units", str(a.get("units") or 1)]
		for pair in (a.get("terms") or "").split(","):
			if pair:
				argv += ["--term", pair]
	if a.get("grace_weeks") is not None:
		argv += ["--grace-weeks", str(a["grace_weeks"])]
	return argv + ["--confirm", "--requested-by", op]


def whatsapp_assign_argv(a: dict, op: str) -> list:
	flag = {"test_number": ["--test-number"], "staging_real_number": ["--staging-real-number"], "reassign": ["--confirm"], "customer": []}[a["kind"]]
	return ["tenant.py", "whatsapp-assign", a["tenant"], "--phone-number-id", a["phone_number_id"], "--phone-number", a["phone_number"], "--waba", a["waba"],
	        *(["--waba-id", a["waba_id"]] if a.get("waba_id") else []), *flag, "--requested-by", op, "--reason", a["reason"]]


def clean_args(action: str, args: dict) -> dict:
	if action not in ACTIONS:
		raise Refused(f"no such action {action!r}")
	_, _, validators, required, _ = ACTIONS[action]
	if not isinstance(args, dict):
		raise Refused("arguments must be an object")
	extra = set(args) - set(validators)
	if extra:
		raise Refused(f"unexpected arguments: {', '.join(sorted(extra))}")
	missing = [k for k in required if args.get(k) in (None, "")]
	if missing:
		raise Refused(f"missing: {', '.join(missing)}")
	out = {}
	for key, check in validators.items():
		if key in args:
			try:
				out[key] = check(args[key])
			except Refused as e:
				raise Refused(f"{key}: {e}") from None
	cross_check(action, out)
	return out


def command(action: str, args: dict, operator: str) -> list:
	script, *rest = ACTIONS[action][4](args, operator)
	return [sys.executable, str(REPO / "ops" / script), *rest]


def displayed(action: str, args: dict) -> dict:
	"""The arguments as they may be shown and logged: sensitive values masked."""
	shown = dict(args)
	if action == "platform_setting" and shown.get("key") in MASKED:
		value = str(shown.get("value", ""))
		shown["value"] = "…" + value[-3:] if len(value) > 3 else "…"
	return shown


# -- signing and confirmation ----------------------------------------------------------------------------------------------------------------
def canonical(obj: dict) -> bytes:
	return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def sign(key: bytes, request: dict) -> str:
	body = {k: v for k, v in request.items() if k != "sig"}
	return hmac.new(key, canonical(body), hashlib.sha256).hexdigest()


def confirm_token(key: bytes, action: str, args: dict, operator: str, issued: int, session: str = "") -> str:
	return f"{issued}.{hmac.new(key, canonical({'a': action, 'g': args, 'o': operator, 's': session, 't': issued}), hashlib.sha256).hexdigest()}"


def confirm_ok(key: bytes, token: str, action: str, args: dict, operator: str, now: float, session: str = "") -> bool:
	try:
		issued = int(token.split(".", 1)[0])
	except (ValueError, AttributeError):
		return False
	return 0 <= now - issued <= CONFIRM_TTL and hmac.compare_digest(token, confirm_token(key, action, args, operator, issued, session))


NEEDS_CODE = frozenset({"staff_2fa_reset"})  # confirmed only after the console has checked the operator's own current 6-digit code


def console_site() -> str:
	import registry

	return str((registry.load_platform().get("console") or {}).get("site_name") or "")


def v_session(v) -> str:
	if not re.fullmatch(r"[0-9a-f]{16,64}", str(v or "")):
		raise Refused("the request must carry the operator's session")
	return str(v)


def audit(entry: dict):
	LOG.parent.mkdir(parents=True, exist_ok=True)
	with LOG.open("a") as f:
		f.write(json.dumps({"at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), **entry}) + "\n")


_lock = threading.Lock()
LONG = frozenset({"backup_run", "new_client"})  # actions that can outlast a web request: started in the background, then asked after with {"action": "job", "args": {"id": ...}}
JOBS = {}


def start_job(action: str, args: dict, operator: str, run, session: str = "") -> str:
	job = secrets.token_hex(6)
	JOBS[job] = {"state": "running", "action": action, "operator": operator, "session": session}

	def work():
		with _lock:
			code, text = run(command(action, args, operator))
		JOBS[job] = {"state": "done" if code == 0 else "failed", "exit": code, "output": text[-4000:], "action": action, "operator": operator, "session": session}
		audit({"operator": operator, "action": action, "args": displayed(action, args), "result": "ok" if code == 0 else "failed", "exit": code, "job": job, "session": session[:8]})

	threading.Thread(target=work, daemon=True).start()
	return job


def handle(key: bytes, request: dict, now: float | None = None, run=None) -> dict:
	"""One request to one answer. `run(argv)` -> (returncode, text) is the part a test replaces."""
	now = time.time() if now is None else now
	run = run or run_command
	action, operator = str(request.get("action", "")), str(request.get("operator", ""))
	session = ""
	try:
		if not hmac.compare_digest(str(request.get("sig", "")), sign(key, request)):
			raise Refused("bad signature")
		if abs(now - int(request.get("ts", 0))) > SKEW:
			raise Refused("the request is stale")
		site = console_site()
		if not site or request.get("site") != site:
			raise Refused("the request does not name the console site")
		operator = v_email(operator)
		session = v_session(request.get("session"))
		if action == "job":  # ask after a background action
			job = JOBS.get(str((request.get("args") or {}).get("id", "")))
			if not job or job["operator"] != operator or job.get("session") != session:
				raise Refused("no such job")
			return {"ok": job["state"] != "failed", **job}
		args = clean_args(action, request.get("args") or {})
	except (Refused, ValueError, TypeError) as e:
		audit({"operator": operator, "action": action, "result": "refused", "why": str(e), "session": session[:8]})
		return {"ok": False, "error": str(e)}
	description, risk, *_ = ACTIONS[action]
	if not request.get("confirm"):
		issued = int(now)
		audit({"operator": operator, "action": action, "args": displayed(action, args), "result": "previewed"})
		return {"ok": True, "preview": {"action": action, "description": description, "risk": risk, "args": displayed(action, args),
		                               "reads_only": risk == "read", "needs_code": action in NEEDS_CODE},
		        "confirm_token": confirm_token(key, action, args, operator, issued, session)}
	if not confirm_ok(key, str(request["confirm"]), action, args, operator, now, session):
		audit({"operator": operator, "action": action, "args": displayed(action, args), "result": "refused", "session": session[:8],
		       "why": "confirmation missing, stale, for other arguments or from another session"})
		return {"ok": False, "error": "the confirmation is missing, stale or for other arguments: ask for the preview again"}
	if action in NEEDS_CODE and request.get("code_checked") is not True:
		audit({"operator": operator, "action": action, "args": displayed(action, args), "result": "refused", "session": session[:8], "why": "the operator's own code was not checked"})
		return {"ok": False, "error": "this action needs your own current two-factor code"}
	if action in LONG:
		return {"ok": True, "job": start_job(action, args, operator, run, session), "state": "running"}
	with _lock:
		code, text = run(command(action, args, operator))
	audit({"operator": operator, "action": action, "args": displayed(action, args), "result": "ok" if code == 0 else "failed", "exit": code, "session": session[:8]})
	return {"ok": code == 0, "exit": code, "output": text[-4000:]}


def run_command(argv: list) -> tuple:
	try:
		out = subprocess.run(argv, capture_output=True, text=True, timeout=TIMEOUT, stdin=subprocess.DEVNULL)
	except subprocess.TimeoutExpired:
		return 124, "timed out"
	return out.returncode, ((out.stdout or "") + (out.stderr or "")).strip()


# -- the service and the client ----------------------------------------------------------------------------------------------------------------------
def load_key() -> bytes:
	if not KEY_FILE.exists():
		raise SystemExit(f"{KEY_FILE} does not exist: run ops/runner.py init-key")
	if KEY_FILE.stat().st_mode & 0o077:
		raise SystemExit(f"{KEY_FILE} must be mode 600")
	return KEY_FILE.read_text().strip().encode()


def init_key():
	if KEY_FILE.exists():
		raise SystemExit(f"{KEY_FILE} already exists (delete it by hand to rotate, then restart the runner)")
	KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
	KEY_FILE.parent.chmod(0o700)
	fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
	with os.fdopen(fd, "w") as f:
		f.write(secrets.token_hex(32) + "\n")
	print(f"wrote {KEY_FILE} (mode 600; the value is never printed)")


class Handler(socketserver.StreamRequestHandler):
	def handle(self):
		raw = self.rfile.readline(MAX_REQUEST + 1)
		try:
			if len(raw) > MAX_REQUEST:
				raise ValueError("too large")
			request = json.loads(raw)
			# "is anything answering": the watchdog asks every minute and the console's check asks too; neither is a request, so neither is logged
			answer = {"ok": True, "pong": True} if request == {"ping": 1} else handle(self.server.key, request)
		except (ValueError, TypeError):
			answer = {"ok": False, "error": "not a valid request"}
		self.wfile.write(json.dumps(answer).encode() + b"\n")


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
	daemon_threads = True


def serve():
	key = load_key()
	SOCKET.parent.mkdir(parents=True, exist_ok=True)
	if SOCKET.exists():
		if ask(SOCKET, {"ping": 1}, timeout=2) is not None:
			raise SystemExit("a runner is already answering on the socket")
		SOCKET.unlink()
	old = os.umask(0o177)
	try:
		server = Server(str(SOCKET), Handler)
	finally:
		os.umask(old)
	server.key = key
	os.chmod(SOCKET, 0o600)
	print(f"runner listening on {SOCKET}", flush=True)
	try:
		server.serve_forever()
	finally:
		server.server_close()
		SOCKET.unlink(missing_ok=True)


def ask(path, request: dict, timeout=3600):
	s = socket.socket(socket.AF_UNIX)
	s.settimeout(timeout)
	try:
		s.connect(str(path))
		s.sendall(json.dumps(request).encode() + b"\n")
		data = b""
		while not data.endswith(b"\n"):
			chunk = s.recv(65536)
			if not chunk:
				break
			data += chunk
		return json.loads(data) if data else None
	except (OSError, ValueError):
		return None
	finally:
		s.close()


def call(action: str, args: dict, operator: str, confirm: str = "", key: bytes | None = None, path=SOCKET, session: str = "", code_checked: bool = False):
	key = key or load_key()
	request = {"action": action, "args": args, "operator": operator, "ts": int(time.time()), "confirm": confirm, "site": console_site(),
	           "session": session or "c1" * 8, "code_checked": code_checked}
	request["sig"] = sign(key, request)
	return ask(path, request)


def main():
	ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
	sub = ap.add_subparsers(dest="cmd", required=True)
	sub.add_parser("serve")
	sub.add_parser("status")
	sub.add_parser("init-key")
	sub.add_parser("check-token")
	c = sub.add_parser("call")
	c.add_argument("action")
	c.add_argument("--args", default="{}")
	c.add_argument("--operator", required=True)
	c.add_argument("--confirm", default="")
	c.add_argument("--session", default="", help="hex session digest (the shell uses a fixed one: preview and confirm must use the same)")
	c.add_argument("--code-checked", action="store_true", help="say the operator's code was checked (the shell holds the key anyway; the console really checks)")
	a = ap.parse_args()
	if a.cmd == "init-key":
		return init_key()
	if a.cmd == "check-token":
		sys.path.insert(0, str(REPO))
		from estate_ops import runner_check

		print(runner_check.token(load_key()))
		return 0
	if a.cmd == "serve":
		return serve()
	if a.cmd == "status":
		up = SOCKET.exists() and ask(SOCKET, {"ping": 1}, timeout=2) is not None
		print("runner: answering" if up else "runner: not running")
		return 0 if up else 1
	out = call(a.action, json.loads(a.args), a.operator, a.confirm, session=a.session, code_checked=a.code_checked)
	print(json.dumps(out, indent=1) if out is not None else "the runner did not answer")
	return 0 if out and out.get("ok") else 1


if __name__ == "__main__":
	sys.exit(main())
