"""The signed one-time Master link (spec section 10): verification. Pure Python (cryptography only), so the ops host
mints and the tests check it without Frappe. Ed25519 over the same canonical JSON as the licence, with the Master's
own keys; audience = the site; valid about 60 s (90 s accepted for clock skew); a nonce used once (checked by the
site against its Master Action Log); a mandatory reason."""

import base64
import json
import time

from estate_ops.licensing import core as signing

LINK_SECONDS = 90


class MasterLinkInvalid(Exception):
	pass


def _b64(data: bytes) -> str:
	return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
	return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def encode_link(doc: dict) -> str:
	return _b64(json.dumps(doc, separators=(",", ":")).encode())


def verify_link(token: str, *, site: str, now: float | None = None, keys: dict) -> dict:
	from cryptography.exceptions import InvalidSignature
	from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

	now = time.time() if now is None else now
	try:
		doc = json.loads(_unb64(token))
		payload, sig = doc["payload"], doc["sig"]
		key = keys[payload["kid"]]
		Ed25519PublicKey.from_public_bytes(base64.b64decode(key)).verify(base64.b64decode(sig), signing.canonical(payload))
	except (ValueError, KeyError, TypeError, InvalidSignature) as e:
		raise MasterLinkInvalid("bad link") from e
	if payload.get("aud") != site:
		raise MasterLinkInvalid("link is for another site")
	if not (payload["iat"] - 30 <= now <= payload["exp"]) or payload["exp"] - payload["iat"] > LINK_SECONDS:
		raise MasterLinkInvalid("link expired")
	if not (isinstance(payload.get("reason"), str) and len(payload["reason"].strip()) >= 3):
		raise MasterLinkInvalid("a reason is required")
	return payload


