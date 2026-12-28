"""The console's way to the ops runner (console v2, spec 4.2): operators only, on the console site only. The signing key and the runner's socket are mounted
ONLY in the console's own container (backend-console), never in the shared tenant backend, so no tenant site can reach either. The console holds no Docker
socket: it asks the runner on the host, which takes only a list of named actions, and only a request that names this site and carries the operator and
their session. Every action is asked twice: preview, then confirm with the token the preview returned."""
import hashlib
import hmac
import json
import pathlib
import re
import socket
import time

import frappe

from estate_ops.console_actions import FORMS
from estate_ops.console_views import require_operator

SOCKET = "/run/estavo-runner/runner.sock"
KEY_FILE = "/run/estavo-runner-key/runner.key"
CODE_TRIES = 5     # wrong two-factor codes in 15 minutes before the operator is locked out of the actions that ask for one


def _key() -> bytes:
	path = pathlib.Path(frappe.conf.get("estavo_runner_key_file") or KEY_FILE)
	if not path.exists():
		frappe.throw("The ops runner is not set up on this host yet (ops/runner.py init-key).")
	return path.read_text().strip().encode()


def reach() -> dict:
	"""Can THIS container read the runner's key and talk to its socket? (Only the console's own container can; check_stack asks.)"""
	key = pathlib.Path(frappe.conf.get("estavo_runner_key_file") or KEY_FILE).exists()
	up = False
	s = socket.socket(socket.AF_UNIX)
	s.settimeout(3)
	try:
		s.connect(frappe.conf.get("estavo_runner_socket") or SOCKET)
		s.sendall(b'{"ping":1}\n')
		up = b"pong" in s.recv(200)
	except OSError:
		pass
	finally:
		s.close()
	return {"key": key, "socket": up}


@frappe.whitelist(allow_guest=True, methods=["GET"])
def reachable():
	"""For check_stack, through the admin channel exactly as an operator's browser arrives: does the console's container see the runner? Only a caller who
	holds the runner's key can ask (header X-Estavo-Check, see runner_check.py); everybody else gets exactly the answer Frappe gives for a path that does not exist."""
	from estate_ops import runner_check

	path = pathlib.Path(frappe.conf.get("estavo_runner_key_file") or KEY_FILE)
	if not path.exists() or not runner_check.valid(path.read_text().strip().encode(), frappe.get_request_header("X-Estavo-Check") or ""):
		# exactly what Frappe answers for a method that does not exist (same status, same body), so nobody can tell this one is here
		frappe.throw("Failed to get method for command estate_ops.console_runner.reachable with module 'estate_ops.console_runner' has no attribute 'reachable'")
	return reach()


def _sign(key: bytes, request: dict) -> str:
	body = {k: v for k, v in request.items() if k != "sig"}
	return hmac.new(key, json.dumps(body, sort_keys=True, separators=(",", ":")).encode(), "sha256").hexdigest()


def _ask(request: dict, timeout=30) -> dict:
	key = _key()
	request["sig"] = _sign(key, request)
	s = socket.socket(socket.AF_UNIX)
	s.settimeout(timeout)
	try:
		s.connect(frappe.conf.get("estavo_runner_socket") or SOCKET)
		s.sendall(json.dumps(request).encode() + b"\n")
		data = b""
		while not data.endswith(b"\n"):
			chunk = s.recv(65536)
			if not chunk:
				break
			data += chunk
		return json.loads(data)
	except (OSError, ValueError):
		frappe.throw("The ops runner is not answering. Start it on the host (ops/runner.py serve; A10).")
	finally:
		s.close()


def _operator() -> str:
	email = frappe.db.get_value("User", frappe.session.user, "email")
	if not email:
		frappe.throw("Your operator account has no e-mail address.")
	return email


def _session() -> str:
	"""A digest of the operator's session (never the session id itself): the runner ties a confirmation to it."""
	return hashlib.sha256(f"estavo-console:{frappe.session.sid}".encode()).hexdigest()[:32]


def _request(action: str, args: dict, confirm: str = "", code_checked: bool = False) -> dict:
	if action not in FORMS and action != "job":
		frappe.throw("No such action.")
	return {"action": action, "args": args or {}, "operator": _operator(), "ts": int(time.time()), "confirm": confirm or "",
	        "site": frappe.local.site, "session": _session(), "code_checked": bool(code_checked)}


def check_code(code) -> bool:
	"""The operator's OWN current 6-digit code from their authenticator app (the one they sign in with). Five wrong tries in 15 minutes lock it; a code
	that has been used once is refused, so a code read over a shoulder or from a log cannot be replayed."""
	import pyotp
	from frappe.twofactor import get_default
	from frappe.utils.password import decrypt

	user = frappe.session.user
	code = "".join(str(code or "").split())
	fails_key, used_key = f"estavo_console_code_fails:{user}", f"estavo_console_code_used:{user}"
	if int(frappe.cache.get_value(fails_key) or 0) >= CODE_TRIES:
		frappe.throw("Too many wrong codes. Wait 15 minutes.")
	secret = get_default(user + "_otpsecret")
	ok = False
	if secret and re.fullmatch(r"\d{6}", code):
		ok = pyotp.TOTP(decrypt(secret, key=f"{user}.otpsecret")).verify(code, valid_window=1) and frappe.cache.get_value(used_key) != code
	if not ok:
		frappe.cache.set_value(fails_key, int(frappe.cache.get_value(fails_key) or 0) + 1, expires_in_sec=900)
		return False
	frappe.cache.delete_value(fails_key)
	frappe.cache.set_value(used_key, code, expires_in_sec=120)
	return True


@frappe.whitelist(methods=["GET"])
def forms():
	require_operator()
	return FORMS


@frappe.whitelist(methods=["POST"])
def preview(action: str, args=None):
	"""What the action would do, and a token to confirm it with. Nothing is run."""
	require_operator()
	return _ask(_request(action, _as_dict(args)))


@frappe.whitelist(methods=["POST"])
def confirm(action: str, token: str, args=None, code=""):
	"""Run the action the preview showed (the token ties it to those arguments, to you, to this session and to the last five minutes). An action that
	resets a person's sign-in also needs your own current two-factor code, so a stolen session alone cannot run it."""
	require_operator()
	checked = False
	if FORMS.get(action, {}).get("needs_code"):
		if not check_code(code):
			frappe.throw("Enter your own current 6-digit code from your authenticator app.")
		checked = True
	answer = _ask(_request(action, _as_dict(args), token, checked), timeout=120)
	try:
		from estate_ops import master

		master.log_action(f"Console action: {action}", target=str(_as_dict(args).get("tenant") or _as_dict(args).get("name") or ""),
		                  reason=str(_as_dict(args).get("reason") or _as_dict(args).get("note") or ""), details=json.dumps({"ok": answer.get("ok")}))
	except Exception:  # the runner's own trail (master-actions.jsonl) is the record; this copy never blocks the action
		frappe.log_error(title="Console action log failed")
	return answer


@frappe.whitelist(methods=["POST"])
def job(job_id: str):
	"""How a background action (a backup) is getting on."""
	require_operator()
	return _ask(_request("job", {"id": job_id}))


def _as_dict(args) -> dict:
	if isinstance(args, str):
		args = json.loads(args or "{}")
	return args if isinstance(args, dict) else {}
