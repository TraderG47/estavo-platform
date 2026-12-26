"""The signed entitlements document (spec 8.3): what ESTAVO Master lets one tenant use. Pure Python, no Frappe.

Signed with the licence key and verified with the same public keys (9.1), but a different document: its payload has
`"type": "entitlements"` and its own keys, so a licence can never pass as entitlements, nor the reverse.

    {"payload": {"v": 1, "type": "entitlements", "kid": ..., "serial": "E-...", "tenant": ..., "site": ...,
                 "short_code": ..., "grants": ["access_codes", ...], "issued_at": "...Z", "issuer": ...},
     "sig": base64 Ed25519 signature of the canonical payload}
"""

import base64
import json
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from estate_ops.licensing.core import canonical

VERSION = 1
TYPE = "entitlements"
PAYLOAD_KEYS = {"v", "type", "kid", "serial", "tenant", "site", "short_code", "grants", "issued_at", "issuer"}
KEY = re.compile(r"^[a-z][a-z0-9_]{1,40}$")


class EntitlementsInvalid(Exception):
	"""Missing, malformed, not signed by a known key, or not for this site."""


def validate_payload(p: dict) -> None:
	if not isinstance(p, dict) or set(p) != PAYLOAD_KEYS:
		raise EntitlementsInvalid("not an entitlements payload")
	if p["type"] != TYPE:
		raise EntitlementsInvalid("not an entitlements document")
	if p["v"] != VERSION or isinstance(p["v"], bool):
		raise EntitlementsInvalid(f"unsupported entitlements version {p['v']!r}")
	for key in ("kid", "serial", "tenant", "site", "short_code", "issued_at", "issuer"):
		if not isinstance(p[key], str) or not p[key]:
			raise EntitlementsInvalid(f"{key} must be a non-empty string")
	grants = p["grants"]
	if not isinstance(grants, list) or any(not isinstance(g, str) or not KEY.match(g) for g in grants):
		raise EntitlementsInvalid("grants must be a list of feature keys")
	if grants != sorted(set(grants)):
		raise EntitlementsInvalid("grants must be sorted and unique")


def sign(payload: dict, private_key: Ed25519PrivateKey) -> dict:
	validate_payload(payload)
	return {"payload": payload, "sig": base64.b64encode(private_key.sign(canonical(payload))).decode()}


def verify(doc, public_keys: dict, *, site: str) -> dict:
	"""The payload of genuine entitlements for `site`, or EntitlementsInvalid."""
	if isinstance(doc, str):
		try:
			doc = json.loads(doc)
		except ValueError as e:
			raise EntitlementsInvalid("not valid JSON") from e
	if not isinstance(doc, dict) or set(doc) != {"payload", "sig"} or not isinstance(doc["payload"], dict):
		raise EntitlementsInvalid("not an entitlements document")
	payload = doc["payload"]
	key = public_keys.get(payload.get("kid"))
	if not key:
		raise EntitlementsInvalid(f"unknown signing key {payload.get('kid')!r}")
	try:
		Ed25519PublicKey.from_public_bytes(base64.b64decode(key)).verify(base64.b64decode(doc["sig"]), canonical(payload))
	except (InvalidSignature, ValueError, TypeError) as e:
		raise EntitlementsInvalid("bad signature") from e
	validate_payload(payload)
	if payload["site"] != site:
		raise EntitlementsInvalid(f"entitlements are for {payload['site']}, not {site}")
	return payload
