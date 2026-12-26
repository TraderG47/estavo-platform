"""WhatsApp per tenant on estavo-hooks (spec 5): the Meta app's callback.

* GET /whatsapp/webhook: Meta's subscription check. hub.verify_token must equal the platform verify token
  (secrets/hooks/whatsapp_verify_token) or one tenant's (secrets/hooks/whatsapp/<tenant>.verify_token).
* POST /whatsapp/webhook: X-Hub-Signature-256 must verify with the Meta app secret (secrets/hooks/whatsapp_app_secret).
  Each change is routed: by metadata.phone_number_id to the one tenant with that number; a WABA-level change (no
  phone_number_id) by WABA id to the tenant whose own WABA it is, or to the platform when it is Flexsource's WABA; else
  logged and dropped. The body is stored once, and forwarded byte for byte with Meta's signature header to every tenant
  site it concerns (a POST holding changes for several tenants reaches each of them; each site skips changes that are not
  its own). Meta always gets 200 once the signature is good, so it never retries an event we have stored.
* One number, one tenant: if two tenant files (any bench, any status) ever claim the same phone_number_id or the same
  phone number, that number is routed to nobody (its changes are stored and dropped with the reason) and an error is
  logged; `cli status` lists the conflict until the registry is fixed.
"""

import hashlib
import hmac
import json
import logging
import re

import requests
import yaml
from werkzeug.wrappers import Request, Response

from estavo_hooks import wa_usage

log = logging.getLogger("estavo_hooks.whatsapp")
SITE_PATH = "/api/method/estate_ops.whatsapp.webhook.meta_webhook"
MAX_BODY = 1024 * 1024
PLATFORM = "platform"


def signature_ok(raw: bytes, header: str, secret: str) -> bool:
	if not secret or not header.startswith("sha256="):
		return False
	expected = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
	return hmac.compare_digest(expected, header)


def normalise_number(value) -> str:
	if value in (None, ""):
		return ""
	s = re.sub(r"[\s().-]", "", str(value))
	return "+" + s[2:] if s.startswith("00") else s


def number_conflicts(cfg) -> dict:
	"""{"id:<phone_number_id>" | "number:<E.164>": [tenant ids]} for every number claimed by more than one tenant file,
	across every bench and status (the registry refuses this; this is the runtime guard)."""
	claims = {}
	for f in sorted(cfg.tenants_dir.glob("*.yaml")):
		try:
			t = yaml.safe_load(f.read_text()) or {}
		except yaml.YAMLError:
			continue
		wa = t.get("whatsapp") or {} if isinstance(t, dict) else {}
		if not isinstance(wa, dict) or not wa.get("phone_number_id"):
			continue
		tid = t.get("id") or f.stem
		claims.setdefault(f"id:{wa['phone_number_id']}", []).append(tid)
		if normalise_number(wa.get("phone_number")):
			claims.setdefault(f"number:{normalise_number(wa.get('phone_number'))}", []).append(tid)
	return {k: sorted(set(v)) for k, v in claims.items() if len(set(v)) > 1}


_alerted = set()


def load_wa_tenants(cfg) -> dict:
	"""The active tenants of this bench that have a WhatsApp number: {tenant id: tenant}. A tenant whose number another
	tenant also claims is left out (never routed to), and the conflict is logged as an error."""
	conflicts = number_conflicts(cfg)
	conflicted = {tid for owners in conflicts.values() for tid in owners}
	for key, owners in conflicts.items():
		if (key, tuple(owners)) not in _alerted:
			_alerted.add((key, tuple(owners)))
			log.error("WhatsApp number %s is claimed by several tenants (%s): not routed until the registry is fixed",
			          key.split(":", 1)[1], ", ".join(owners))
	out, blocked = {}, {}
	for f in sorted(cfg.tenants_dir.glob("*.yaml")):
		t = yaml.safe_load(f.read_text()) or {}
		wa = t.get("whatsapp") or {}
		if t.get("id") in conflicted and wa.get("phone_number_id"):
			blocked[str(wa["phone_number_id"])] = sorted(o for owners in conflicts.values() if t["id"] in owners for o in owners)
			continue
		if t.get("bench") != cfg.bench or t.get("status") not in ("active", None):
			continue
		if wa.get("phone_number_id"):
			out[t["id"]] = t
	out["__blocked__"] = blocked
	return out


def route_change(tenants: dict, waba_entry_id: str, change: dict):
	"""(tenant id | PLATFORM | None, reason) for one change of one entry."""
	blocked = tenants.get("__blocked__") or {}
	tenants = {k: v for k, v in tenants.items() if k != "__blocked__"}
	value = change.get("value") if isinstance(change.get("value"), dict) else {}
	number = str((value.get("metadata") or {}).get("phone_number_id") or "") if isinstance(value.get("metadata"), dict) else ""
	if number:
		for tid, t in tenants.items():
			if str(t["whatsapp"]["phone_number_id"]) == number:
				return tid, "number"
		if number in blocked:
			return None, f"number {number} claimed by several tenants ({', '.join(sorted(set(blocked[number])))})"
		return None, f"unknown number {number}"
	waba = str(waba_entry_id or "")
	for tid, t in tenants.items():
		wa = t["whatsapp"]
		if wa.get("waba") == "estate" and str(wa.get("waba_id") or "") == waba:
			return tid, "own WABA"
	if any(t["whatsapp"].get("waba") == "flexsource" and str(t["whatsapp"].get("waba_id") or "") == waba for t in tenants.values()):
		return PLATFORM, "Flexsource WABA"
	return None, f"unknown WABA {waba or '(none)'}"


def route_payload(tenants: dict, payload: dict) -> tuple:
	"""({tenant id: [field, ...]}, [(reason, field)] for platform and dropped changes)."""
	targets, other = {}, []
	for entry in payload.get("entry") or []:
		if not isinstance(entry, dict):
			continue
		for change in entry.get("changes") or []:
			if not isinstance(change, dict):
				continue
			tid, reason = route_change(tenants, entry.get("id"), change)
			field = str(change.get("field") or "")
			if tid and tid != PLATFORM:
				targets.setdefault(tid, []).append(field)
			else:
				other.append((PLATFORM if tid == PLATFORM else reason, field))
	return targets, other


class WhatsApp:
	def __init__(self, hooks):
		self.hooks = hooks
		self.cfg = hooks.cfg
		self.ledger = hooks.ledger
		self.http = hooks.http

	def tenants(self) -> dict:
		"""Routable tenants only (route_payload reads the conflicts from the same table)."""
		return {k: v for k, v in load_wa_tenants(self.cfg).items() if k != "__blocked__"}

	# -- secrets (read when used, never logged) ---------------------------------------------------------------------
	def _secret(self, *parts) -> str:
		p = self.cfg.secrets_dir.joinpath(*parts)
		return p.read_text().strip() if p.exists() else ""

	def app_secret(self) -> str:
		return self._secret("whatsapp_app_secret")

	def verify_tokens(self) -> list:
		tokens = [self._secret("whatsapp_verify_token")]
		tokens += [self._secret("whatsapp", f"{tid}.verify_token") for tid in self.tenants()]
		return [t for t in tokens if t]

	# -- the listener ---------------------------------------------------------------------------------------------------
	def handle(self, request: Request) -> Response:
		if request.method == "GET":
			return self.subscribe(request)
		return self.receive(request)

	def subscribe(self, request: Request) -> Response:
		args = request.args
		given = args.get("hub.verify_token", "")
		if args.get("hub.mode") == "subscribe" and given and any(hmac.compare_digest(given, t) for t in self.verify_tokens()):
			return Response(args.get("hub.challenge", ""), status=200, content_type="text/plain")
		return Response("Forbidden", status=403, content_type="text/plain")

	def receive(self, request: Request) -> Response:
		ip = self.hooks.client_ip(request)
		if (request.content_length or 0) > MAX_BODY:
			self.ledger.add_wa_event(ip=ip, valid=False, reason="body too large")
			return Response("Forbidden", status=403, content_type="text/plain")
		raw = request.get_data(cache=False)
		header = request.headers.get("X-Hub-Signature-256", "")
		if not signature_ok(raw, header, self.app_secret()):
			self.ledger.add_wa_event(ip=ip, valid=False, reason="bad signature")
			return Response("Forbidden", status=403, content_type="text/plain")
		try:
			payload = json.loads(raw)
			if not isinstance(payload, dict):
				raise ValueError
		except ValueError:
			self.ledger.add_wa_event(ip=ip, valid=False, reason="not JSON")
			return Response("ok", status=200)  # signed by Meta but unreadable: kept as invalid, not retried
		wa_tenants = load_wa_tenants(self.cfg)
		targets, other = route_payload(wa_tenants, payload)
		event_id = self.ledger.add_wa_event(ip=ip, valid=True, reason="", raw=raw.decode("utf-8", "replace"), signature=header,
			tenants=sorted(targets), platform=[f for r, f in other if r == PLATFORM],
			dropped=[f"{r}: {f}" for r, f in other if r != PLATFORM])
		try:
			wa_usage.record(self.ledger, wa_tenants, self.hooks.env_of, payload)  # priced messages are counted for the monthly charge (spec 6)
		except Exception:  # metering never stops the listener answering Meta
			log.exception("recording WhatsApp usage failed (event %s)", event_id)
		for reason, field in other:
			if reason != PLATFORM:
				log.warning("WhatsApp change dropped (event %s): %s, field %s", event_id, reason, field)
		for tid in sorted(targets):
			self.forward(event_id, tid, raw, header)
		return Response("ok", status=200)

	def forward(self, event_id: int, tid: str, raw: bytes, signature: str) -> bool:
		t = self.tenants().get(tid)
		if not t:
			self.ledger.mark_wa_forwarded(event_id, tid, False, "tenant no longer has a number")
			return False
		try:
			r = self.http.post(self.cfg.frontend + SITE_PATH, data=raw, timeout=20, headers={
				"Host": t["site_name"], "Content-Type": "application/json", "X-Hub-Signature-256": signature,
				"X-Estavo-WA-Event": str(event_id)})
			ok = r.status_code == 200
			self.ledger.mark_wa_forwarded(event_id, tid, ok, "" if ok else f"HTTP {r.status_code}")
			return ok
		except requests.RequestException as e:
			self.ledger.mark_wa_forwarded(event_id, tid, False, type(e).__name__)
			return False

	def retry_forwards(self) -> int:
		sent = 0
		for row in self.ledger.pending_wa_forwards():
			if self.forward(row["event"], row["tenant"], row["raw"].encode(), row["signature"]):
				sent += 1
		return sent
