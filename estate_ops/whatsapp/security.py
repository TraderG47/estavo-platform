import hashlib
import hmac

import frappe


def verify_webhook_signature(raw_body: bytes, signature_header: str) -> bool:
	"""Validates Meta's X-Hub-Signature-256 header against the configured
	app secret. Returns False (never raises) on any missing config or
	mismatch, so callers can just reject the request."""
	app_secret = frappe.conf.get("whatsapp_app_secret")
	if not app_secret or not signature_header or not signature_header.startswith("sha256="):
		return False

	expected = "sha256=" + hmac.new(
		app_secret.encode(), raw_body, hashlib.sha256
	).hexdigest()
	return hmac.compare_digest(expected, signature_header)
