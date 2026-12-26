"""The console's way to the ops runner (console v2, spec 4.2): operators only, on the console site only. The console holds no keys of its own beyond the
shared signing key for the runner, and no Docker socket: it asks the runner on the host (a Unix socket mounted read-write into this container), which
takes only a list of named actions. Every action is asked twice: preview, then confirm with the token the preview returned."""
import hashlib  # noqa: F401  (the signature is made with hmac below)
import hmac
import json
import pathlib
import socket
import time

import frappe

from estate_ops.console_actions import FORMS
from estate_ops.console_views import require_operator

SOCKET = "/run/estavo-runner/runner.sock"
KEY_FILE = "/run/estavo-secrets/runner.key"


def _key() -> bytes:
	path = pathlib.Path(frappe.conf.get("estavo_runner_key_file") or KEY_FILE)
	if not path.exists():
		frappe.throw("The ops runner is not set up on this host yet (ops/runner.py init-key).")
	return path.read_text().strip().encode()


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


def _request(action: str, args: dict, confirm: str = "") -> dict:
	if action not in FORMS and action != "job":
		frappe.throw("No such action.")
	return {"action": action, "args": args or {}, "operator": _operator(), "ts": int(time.time()), "confirm": confirm or ""}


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
def confirm(action: str, token: str, args=None):
	"""Run the action the preview showed (the token ties it to those arguments, to you, and to the last five minutes)."""
	require_operator()
	answer = _ask(_request(action, _as_dict(args), token), timeout=120)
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
