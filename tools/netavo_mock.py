#!/usr/bin/env python3
"""A mock NETAVO server, generated from the frozen contract docs/api/netavo-open-api-v1.0.0.yaml. TESTS ONLY.

It answers in process (`MockNetavo.request(...)`): there is no network code in the default path, so it cannot be pointed at, or confused with, a
real NETAVO. `serve()` offers the same thing over HTTP on 127.0.0.1 and refuses any other address. Every reply carries `X-Netavo-Mock: true`.

What it takes from the contract (nothing is typed in by hand):
  * the routes, from `paths`; the required scopes of each operation, from its `security`;
  * every request body, validated against its schema (a body that fails is a 422 problem, as the contract says);
  * every response, built from the response schema (its `example`, else a minimal valid value) and checked against it by the tests.
What it adds is the behaviour the contract describes in words, for the calls the first ESTAVO release makes (status and holds): a service must
exist (404), one active hold per client and service unless `replace` (409 hold_exists), a repeat of an Idempotency-Key returns the first answer,
`dry_run` changes nothing, the kill switch and a dry-run-only mode refuse with 423, a reason code outside the client's allowed list is refused,
a per-day cap is counted, and each change appends to the event list. Anything else is answered from the schema alone.

Nothing here is a real person, estate, username, realm or URL: the services a test creates are made by the test."""
import copy
import itertools
import json
import pathlib
import re
import uuid
from datetime import datetime, timezone

import yaml
from jsonschema import Draft202012Validator, FormatChecker

SPEC = pathlib.Path(__file__).resolve().parents[1] / "docs/api/netavo-open-api-v1.0.0.yaml"
PREFIX = "/api/netavo/v1"


class Response:
	def __init__(self, status: int, body=None, headers: dict | None = None):
		self.status, self.body, self.headers = status, body, {"X-Netavo-Mock": "true", **(headers or {})}

	def __repr__(self):
		return f"<Response {self.status} {json.dumps(self.body)[:120]}>"


def problem(status: int, code: str, detail: str = "") -> Response:
	return Response(status, {"type": f"urn:netavo:problem:{code}", "title": code.replace("_", " "), "status": status, "detail": detail, "code": code},
	                {"Content-Type": "application/problem+json"})


class MockNetavo:
	def __init__(self, spec_path=SPEC, now=None):
		self.spec = yaml.safe_load(pathlib.Path(spec_path).read_text())
		self.now = now or (lambda: datetime.now(timezone.utc))
		self.routes = [(m.upper(), re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", p) + "$"), p, op)
		               for p, ops in self.spec["paths"].items() for m, op in ops.items() if m in ("get", "post", "put", "patch", "delete")]
		self.routes.sort(key=lambda r: ("{" in r[2], -len(r[2])))  # fixed paths (/services/lookup) before parametrised ones
		self.validator_store = {"": self.spec}
		self.clients = {}      # client_id -> {"secret", "scopes", "allowed_reason_codes", "caps"}
		self.tokens = {}       # access token -> client_id
		self.services = {}     # service_id -> Service dict
		self.holds = {}        # hold_id -> Hold dict
		self.idempotent = {}   # (client_id, key) -> Response
		self.events = []
		self.kill_switch = False
		self.dry_run_only = False
		self.forced = {}       # (METHOD, template path) -> status: make the next calls answer a documented status (cleared by `reset_forced`)
		self._ids = itertools.count(1)
		self.calls = []        # (method, path, status) of every request: for assertions

	# -- set-up a test uses ---------------------------------------------------------------------------------------------------------
	def add_client(self, client_id: str, secret: str, scopes, allowed_reason_codes=None, per_day: int = 100):
		self.clients[client_id] = {"secret": secret, "scopes": list(scopes), "allowed_reason_codes": allowed_reason_codes, "per_day": per_day, "used": 0}

	def add_service(self, service_id: str, **fields) -> dict:
		svc = {"service_id": service_id, "customer_id": f"c-{service_id}", "service_type": "internet", "plan": "plan-a", "status": "active",
		       "effective_status": "active", "suspension_reasons": [], **fields}
		self.services[service_id] = svc
		return svc

	def force(self, method: str, template: str, status: int):
		if str(status) not in self.spec["paths"][template][method.lower()]["responses"]:
			raise ValueError(f"{status} is not a documented response of {method} {template}")
		self.forced[(method.upper(), template)] = status

	# -- the contract, used to check ------------------------------------------------------------------------------------------------
	def validator(self, schema: dict) -> Draft202012Validator:
		from jsonschema import RefResolver

		return Draft202012Validator(schema, resolver=RefResolver.from_schema(self.spec), format_checker=FormatChecker())

	def schema_errors(self, schema: dict, value) -> list:
		return [e.message for e in self.validator(schema).iter_errors(value)]

	def response_schema(self, op: dict, status: int):
		resp = op["responses"].get(str(status), {})
		if "$ref" in resp:
			resp = self.spec["components"]["responses"][resp["$ref"].rsplit("/", 1)[-1]]
		for ctype, body in (resp.get("content") or {}).items():
			return body.get("schema")
		return None

	def synth(self, schema, depth=0):
		"""A minimal value that satisfies a schema: its example or default, else built from its type."""
		if schema is None:
			return {}
		if "$ref" in schema:
			return self.synth(self.spec["components"]["schemas"][schema["$ref"].rsplit("/", 1)[-1]], depth)
		if "example" in schema:
			return copy.deepcopy(schema["example"])
		for key in ("anyOf", "oneOf"):
			if key in schema:
				return self.synth(schema[key][0], depth)
		if "allOf" in schema:
			out = {}
			for part in schema["allOf"]:
				out.update(self.synth(part, depth))
			return out
		if "enum" in schema:
			return schema["enum"][0]
		t = schema.get("type")
		t = [x for x in t if x != "null"][0] if isinstance(t, list) and [x for x in t if x != "null"] else t
		if t == "object" or "properties" in schema:
			if depth > 6:
				return {}
			return {k: self.synth(v, depth + 1) for k, v in (schema.get("properties") or {}).items()}
		if t == "array":
			return [] if depth > 6 else [self.synth(schema.get("items") or {}, depth + 1)]
		if t == "integer":
			return int(schema.get("minimum", 0))
		if t == "number":
			return float(schema.get("minimum", 0))
		if t == "boolean":
			return False
		fmt = schema.get("format")
		if fmt == "date-time":
			return self.now().isoformat()
		if fmt == "date":
			return self.now().date().isoformat()
		if fmt == "uri":
			return "urn:netavo:mock"
		return "x" * int(schema.get("minLength", 1))

	# -- one request ------------------------------------------------------------------------------------------------------------------
	def request(self, method: str, path: str, headers: dict | None = None, body=None, query: dict | None = None) -> Response:
		resp = self._handle(method.upper(), path, {k.lower(): v for k, v in (headers or {}).items()}, body, query or {})
		self.calls.append((method.upper(), path, resp.status))
		return resp

	def _handle(self, method, path, headers, body, query) -> Response:
		path = path.removeprefix(PREFIX) or "/"
		for m, rx, template, op in self.routes:
			match = rx.match(path)
			if m == method and match:
				break
		else:
			return problem(404, "not_found", f"no such route {method} {path}")
		args = match.groupdict()
		if template != "/oauth/token":
			client_id, bad = self.authenticate(headers, op)
			if bad:
				return bad
		else:
			client_id = None
		forced = self.forced.pop((method, template), None)
		if forced:
			return self.answer(op, forced, args)
		if template == "/oauth/token":
			return self.token(body)
		if body is not None and op.get("requestBody"):
			schema = next(iter(op["requestBody"]["content"].values()))["schema"]
			errors = self.schema_errors(schema, body)
			if errors:
				return problem(422, "reason_required" if any("reason" in e for e in errors) else "invalid_type", "; ".join(errors)[:300])
		elif op.get("requestBody", {}).get("required") and body is None:
			return problem(422, "invalid_type", "a body is required")
		if template == "/client":
			c = self.clients[client_id]
			return Response(200, {"client_id": client_id, "name": client_id, "scopes": c["scopes"], "allowed_reason_codes": c["allowed_reason_codes"] or [],
			                      "caps": {"per_day": c["per_day"], "remaining_today": c["per_day"] - c["used"]}})
		if template == "/services/{service_id}":
			svc = self.services.get(args["service_id"])
			return Response(200, svc) if svc else problem(404, "service_not_found")
		if template == "/services":
			return Response(200, {"items": list(self.services.values()), "next_cursor": None})
		if template == "/services/{service_id}/holds" and method == "GET":
			return Response(200, {"items": [h for h in self.holds.values() if h["service_id"] == args["service_id"]], "next_cursor": None})
		if template == "/services/{service_id}/holds" and method == "POST":
			return self.place_hold(client_id, args["service_id"], headers, body, query)
		if template == "/holds/{hold_id}/release":
			return self.release_hold(client_id, args["hold_id"], headers, body)
		if template == "/events":
			return Response(200, {"items": list(self.events), "next_cursor": None})
		return self.answer(op, min(int(c) for c in op["responses"] if c.startswith("2")), args)

	def answer(self, op, status, args=None) -> Response:
		"""A response built from the contract's schema for that status."""
		if str(status) not in op["responses"]:
			return problem(500, "mock_gap", f"{status} is not documented")
		schema = self.response_schema(op, status)
		if status >= 400:
			return problem(status, {404: "service_not_found", 409: "hold_exists", 422: "invalid_type", 423: "kill_switch"}.get(status, "safety_check_failed"))
		return Response(status, self.synth(schema) if schema else None)

	# -- the token and the scopes -------------------------------------------------------------------------------------------------------
	def token(self, form) -> Response:
		form = form or {}
		c = self.clients.get(form.get("client_id"))
		if form.get("grant_type") != "client_credentials" or not c or c["secret"] != form.get("client_secret"):
			return problem(401, "token_invalid", "bad client credentials")
		wanted = (form.get("scope") or " ".join(c["scopes"])).split()
		if not set(wanted) <= set(c["scopes"]):
			return problem(401, "scope_missing", "scope not granted")
		token = uuid.uuid4().hex
		self.tokens[token] = (form["client_id"], wanted)
		return Response(200, {"access_token": token, "token_type": "Bearer", "expires_in": 3600, "scope": " ".join(wanted)})

	def authenticate(self, headers, op):
		auth = headers.get("authorization", "")
		entry = self.tokens.get(auth.removeprefix("Bearer ").strip()) if auth.startswith("Bearer ") else None
		if not entry:
			return None, problem(401, "token_invalid", "no valid bearer token")
		client_id, granted = entry
		options = [s.get("oauth2", []) for s in op.get("security", [{"oauth2": []}])]
		if not any(set(need) <= set(granted) for need in options):
			return client_id, problem(403, "scope_missing", f"needs one of {options}")
		return client_id, None

	# -- holds ------------------------------------------------------------------------------------------------------------------------------
	def event(self, kind: str, **data):
		self.events.append({"id": f"evt-{next(self._ids)}", "type": kind, "occurred_at": self.now().isoformat(), "data": data})

	def place_hold(self, client_id, service_id, headers, body, query) -> Response:
		key = headers.get("idempotency-key")
		if not key:
			return problem(422, "invalid_type", "Idempotency-Key is required")
		if (client_id, key) in self.idempotent:
			return self.idempotent[(client_id, key)]
		svc = self.services.get(service_id)
		if not svc:
			return problem(404, "service_not_found")
		c = self.clients[client_id]
		if self.kill_switch:
			return problem(423, "kill_switch", "the kill switch is on")
		if self.dry_run_only and not body.get("dry_run"):
			return problem(423, "dry_run_only", "this client may only dry-run")
		allowed = c["allowed_reason_codes"]
		if allowed is not None and body["reason_code"] not in allowed:
			return problem(422, "reason_code_not_allowed", body["reason_code"])
		active = next((h for h in self.holds.values() if h["service_id"] == service_id and h["client"] == client_id and h["state"] == "active"), None)
		replace = bool(body.get("replace")) or str(query.get("replace")).lower() == "true"
		if active and not replace:
			return problem(409, "hold_exists", active["hold_id"])
		if not body.get("dry_run") and c["used"] >= c["per_day"]:
			return problem(423, "cap_exceeded", "per-day cap reached")
		hold = {"hold_id": f"h-{next(self._ids)}", "service_id": service_id, "client": client_id, "type": body["type"], "mode": body.get("mode", "walled_garden"),
		        "reason_code": body["reason_code"], "reason": body["reason"], "requested_by": body["requested_by"], "client_reference": body["client_reference"],
		        "state": "active", "started_at": self.now().isoformat(), "ends_at": body.get("ends_at"), "released_at": None, "billing_mode": "freeze",
		        "network_state": "pending", "release_trigger": None, "previous_type": active["type"] if active else None}
		result = {"dry_run": bool(body.get("dry_run")), "hold": hold, "service": dict(svc), "network_action": "skipped_dry_run" if body.get("dry_run") else "queued",
		          "messages": [], "customer_message": "mock notice", "cap_remaining": {"per_request": 50, "per_day": c["per_day"] - c["used"]}}
		if not body.get("dry_run"):
			if active:
				active["state"] = "released"
				active["release_trigger"] = "client"
				self.event("hold.replaced", hold_id=active["hold_id"], service_id=service_id)
			c["used"] += 1
			self.holds[hold["hold_id"]] = hold
			svc["effective_status"] = "suspended"
			svc["suspension_reasons"].append({"source": "external_hold", "hold_id": hold["hold_id"], "client": client_id, "reason_code": hold["reason_code"]})
			self.event("hold.placed", hold_id=hold["hold_id"], service_id=service_id, client_reference=hold["client_reference"])
		resp = Response(201, result)
		self.idempotent[(client_id, key)] = resp
		return resp

	def apply(self, hold_id: str, ok: bool = True):
		"""The network step finishing (a test calls this): `hold.applied` or `hold.failed`, as NETAVO would send."""
		hold = self.holds[hold_id]
		hold["network_state"] = "applied" if ok else "failed"
		self.event("hold.applied" if ok else "hold.failed", hold_id=hold_id, service_id=hold["service_id"], client_reference=hold["client_reference"])

	def release_hold(self, client_id, hold_id, headers, body) -> Response:
		key = headers.get("idempotency-key")
		if key and (client_id, key) in self.idempotent:
			return self.idempotent[(client_id, key)]
		hold = self.holds.get(hold_id)
		if not hold:
			return problem(404, "hold_not_found")
		if hold["client"] != client_id:
			return problem(409, "hold_not_owned")
		if hold["state"] != "active":
			return problem(409, "hold_not_found", "already released")
		svc = self.services[hold["service_id"]]
		result = {"dry_run": bool(body.get("dry_run")), "hold": dict(hold), "service": dict(svc), "network_action": "skipped_dry_run" if body.get("dry_run") else "queued",
		          "messages": [], "customer_message": "mock notice"}
		if not body.get("dry_run"):
			hold.update(state="released", released_at=self.now().isoformat(), release_trigger="client")
			svc["suspension_reasons"] = [r for r in svc["suspension_reasons"] if r.get("hold_id") != hold_id]
			if not svc["suspension_reasons"]:
				svc["effective_status"] = svc["status"]
			self.event("hold.released", hold_id=hold_id, service_id=hold["service_id"], client_reference=hold["client_reference"])
			result["hold"] = dict(hold)
		resp = Response(200, result)
		if key:
			self.idempotent[(client_id, key)] = resp
		return resp


def serve(mock: MockNetavo, host: str = "127.0.0.1", port: int = 0):
	"""The same mock over HTTP, for a test that needs a socket. Loopback only: any other address is refused."""
	if host not in ("127.0.0.1", "::1", "localhost"):
		raise ValueError("the NETAVO mock listens on loopback only")
	from http.server import BaseHTTPRequestHandler, HTTPServer
	from urllib.parse import parse_qs, urlsplit

	class Handler(BaseHTTPRequestHandler):
		def handle_any(self):
			parts = urlsplit(self.path)
			raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)) if self.headers.get("Content-Length") else b""
			ctype = self.headers.get("Content-Type", "")
			if raw and "json" in ctype:
				body = json.loads(raw)
			elif raw:
				body = {k: v[0] for k, v in parse_qs(raw.decode()).items()}
			else:
				body = None
			r = mock.request(self.command, parts.path, dict(self.headers), body, {k: v[0] for k, v in parse_qs(parts.query).items()})
			data = json.dumps(r.body).encode() if r.body is not None else b""
			self.send_response(r.status)
			for k, v in {"Content-Type": "application/json", **r.headers}.items():
				self.send_header(k, v)
			self.send_header("Content-Length", str(len(data)))
			self.end_headers()
			self.wfile.write(data)

		do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_any

		def log_message(self, *a):
			pass

	return HTTPServer((host, port), Handler)
