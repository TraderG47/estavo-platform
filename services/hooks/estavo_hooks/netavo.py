"""NETAVO's webhook, received here so that no tenant site is exposed to NETAVO (spec netavo section 7).

POST /netavo/webhook/<connection-id> (the public listener, the same one Paystack uses):
1. the connection is found in the registry (tenant file: `netavo: {connection_id: ...}`); an unknown id gets the bare 404;
2. `X-Netavo-Signature: t=<unix>,v1=<hmac-sha256 of "t.body">` (and `v1old=` during a secret rotation) is verified with the connection's secret
   (`secrets/hooks/netavo/<connection-id>.secret`, and `.previous` while a rotation overlaps); more than 5 minutes off, or no match, is refused;
   five refusals for one connection within an hour raise one alert;
3. the event is deduplicated on `event_id` (kept 30 days, as NETAVO keeps its events);
4. it is forwarded to the tenant's site, signed with that site's own credential, and retried until the site answers 200.
NETAVO gets 200 once an event is stored, so it never retries one we hold."""
import hashlib
import hmac
import json
import logging
import time

import requests
import yaml
from werkzeug.wrappers import Request, Response

log = logging.getLogger("estavo_hooks.netavo")
PREFIX = "/netavo/webhook/"
SITE_PATH = "/api/method/estate_ops.netavo.webhook.event"
MAX_BODY = 1024 * 1024
SKEW = 300
ALERT_AFTER = 5


def not_found():
	return Response("Not Found", status=404, content_type="text/plain")


def parse_signature(header: str) -> tuple:
	"""(t, [candidate signatures]) from `t=...,v1=...,v1old=...`; (None, []) when it is not in that form."""
	parts = {}
	for item in (header or "").split(","):
		k, _, v = item.strip().partition("=")
		if k and v:
			parts.setdefault(k, v)
	try:
		t = int(parts.get("t", ""))
	except ValueError:
		return None, []
	return t, [parts[k] for k in ("v1", "v1old") if k in parts]


def signature_ok(raw: bytes, header: str, secrets: list, now: float | None = None) -> str:
	""""" when good, else the reason it is refused."""
	t, candidates = parse_signature(header)
	if t is None or not candidates:
		return "no usable signature"
	if abs((time.time() if now is None else now) - t) > SKEW:
		return "timestamp more than 5 minutes off"
	for secret in secrets:
		want = hmac.new(secret.encode(), f"{t}.".encode() + raw, hashlib.sha256).hexdigest()
		if any(hmac.compare_digest(want, c) for c in candidates):
			return ""
	return "bad signature"


class Netavo:
	def __init__(self, hooks):
		self.hooks = hooks
		self.cfg = hooks.cfg
		self.ledger = hooks.ledger
		self.http = hooks.http

	def connections(self) -> dict:
		"""{connection id: tenant} for the active tenants of this bench that have a NETAVO connection. An id two tenants claim belongs to nobody."""
		found, dup = {}, set()
		for f in sorted(self.cfg.tenants_dir.glob("*.yaml")):
			try:
				t = yaml.safe_load(f.read_text()) or {}
			except yaml.YAMLError:
				continue
			cid = str(((t.get("netavo") or {}) if isinstance(t, dict) else {}).get("connection_id") or "")
			if not cid or t.get("bench") != self.cfg.bench or t.get("status") not in ("active", None):
				continue
			if cid in found:
				dup.add(cid)
			found[cid] = t
		return {k: v for k, v in found.items() if k not in dup}

	def secrets(self, cid: str) -> list:
		out = []
		for name in (f"{cid}.secret", f"{cid}.previous"):
			p = self.cfg.secrets_dir / "netavo" / name
			if p.exists() and p.read_text().strip():
				out.append(p.read_text().strip())
		return out

	def handle(self, request: Request, cid: str) -> Response:
		ip = self.hooks.client_ip(request)
		if "/" in cid or cid.startswith(".") or cid not in (tenants := self.connections()):
			return not_found()
		tenant = tenants[cid]
		if (request.content_length or 0) > MAX_BODY:
			return self.refuse(cid, tenant, ip, "body too large")
		raw = request.get_data(cache=False)
		why = signature_ok(raw, request.headers.get("X-Netavo-Signature", ""), self.secrets(cid))
		if why:
			return self.refuse(cid, tenant, ip, why)
		try:
			payload = json.loads(raw)
			event_id = str(payload["event_id"])
			event = str(payload.get("type") or payload.get("event") or "")
		except (ValueError, KeyError, TypeError):
			return self.refuse(cid, tenant, ip, "not an event")  # signed but unreadable: not stored, so NETAVO's retries show it
		if self.ledger.add_netavo_event(event_id=event_id, connection=cid, tenant=tenant["id"], event=event[:80], raw=raw.decode("utf-8", "replace"),
		                                replay=request.headers.get("Netavo-Replay", "")[:80]):
			self.forward(self.ledger.query("select * from netavo_events where event_id = ?", (event_id,))[0], tenant)
		return Response("ok", status=200)

	def refuse(self, cid: str, tenant: dict, ip: str, reason: str) -> Response:
		self.ledger.add_netavo_reject(cid, ip, reason)
		if self.ledger.netavo_rejects_since(cid) >= ALERT_AFTER:
			hour = time.strftime("%Y-%m-%d %H", time.gmtime())
			self.ledger.alert_once("netavo webhook refused", tenant["id"], "", f"{cid}@{hour}",
			                       f"{ALERT_AFTER} or more NETAVO webhook deliveries for {cid} were refused within an hour (last reason: {reason}). Check the connection's secret.")
		return not_found()

	def forward(self, row: dict, tenant: dict) -> bool:
		token = self.cfg.site_token(tenant["site_name"])
		if not token:
			self.ledger.mark_netavo_forwarded(row["event_id"], False, "no site credential")
			return False
		raw = row["raw"].encode()
		ts = str(int(time.time()))
		sig = hmac.new(token.encode(), f"{ts}.netavo.".encode() + raw, hashlib.sha256).hexdigest()
		try:
			r = self.http.post(self.cfg.frontend + SITE_PATH, data=raw, timeout=20, headers={
				"Host": tenant["site_name"], "Content-Type": "application/json", "X-Estavo-Timestamp": ts, "X-Estavo-Signature": sig,
				"X-Estavo-Event": row["event_id"], "X-Estavo-Replay": row.get("replay") or ""})
			ok = r.status_code == 200
			self.ledger.mark_netavo_forwarded(row["event_id"], ok, "" if ok else f"HTTP {r.status_code}")
			return ok
		except requests.RequestException as e:
			self.ledger.mark_netavo_forwarded(row["event_id"], False, type(e).__name__)
			return False

	def retry_forwards(self) -> int:
		tenants = {t["id"]: t for t in self.connections().values()}
		sent = 0
		for row in self.ledger.pending_netavo_forwards():
			t = tenants.get(row["tenant"])
			if t and self.forward(row, t):
				sent += 1
		self.ledger.prune_netavo()
		return sent
