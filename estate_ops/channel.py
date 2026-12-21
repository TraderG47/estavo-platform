"""The admin channel (spec 4.3): which requests came through the private admin frontend.

The admin frontend sets `X-Estavo-Channel: <secret>` on every request it proxies, replacing whatever a client sent; the public
frontend clears the header everywhere. Frappe therefore trusts the channel only when the header equals the secret held in a file
that is mounted into the backend (`/run/estavo-channel/secret`, `~/estavo-stack/secrets/admin-channel` on the host). A missing file
means there is no admin channel at all: no request is ever an admin request.

The rules that depend on the channel (master.py) apply only when `estavo_admin_enforce` is set in the common site config
(`ops/stack.sh admin-enforce on`), after the admin frontend has been shown to work."""

import hmac
import os

import frappe

HEADER = "X-Estavo-Channel"
SECRET_FILE = "/run/estavo-channel/secret"
ADMIN_ROLES = ("System Manager", "ESTAVO Master", "Flexsource Operations Master")  # a user holding either is an admin-only account (with Administrator and the Master user)

_cache = {"path": None, "mtime": None, "secret": ""}


def logger(name: str):
	"""frappe.logger drops everything below ERROR unless told otherwise: these are warnings, and they must be written."""
	import logging

	log = frappe.logger(name)
	log.setLevel(logging.INFO)
	return log


def secret() -> str:
	"""The channel secret, re-read when its file changes; empty if the file is missing or unreadable."""
	path = frappe.conf.get("estavo_channel_secret_file") or SECRET_FILE
	try:
		mtime = os.stat(path).st_mtime
		if _cache["path"] != path or _cache["mtime"] != mtime:
			with open(path) as f:
				_cache.update(path=path, mtime=mtime, secret=f.read().strip())
		return _cache["secret"]
	except OSError:
		return ""


def on_admin_channel() -> bool:
	"""True only for a request carrying the right secret. A wrong non-empty value is logged and is a public request."""
	if getattr(frappe.local, "request", None) is None:
		return False
	cached = getattr(frappe.local, "estavo_on_admin_channel", None)
	if cached is not None:
		return cached
	given = frappe.get_request_header(HEADER) or ""
	known = secret()
	ok = bool(known) and bool(given) and hmac.compare_digest(given.encode(), known.encode())
	if given and not ok:
		logger("estavo_channel").warning("request with a wrong %s value from %s", HEADER, getattr(frappe.local, "request_ip", "?"))
	frappe.local.estavo_on_admin_channel = ok
	return ok


def enforcing() -> bool:
	"""The channel rules are on (set by Gabriel's `ops/stack.sh admin-enforce on`, not before the admin frontend works)."""
	return bool(frappe.conf.get("estavo_admin_enforce"))


def is_admin_only(user: str | None) -> bool:
	"""Administrator, the site's Master user, and anyone holding System Manager or ESTAVO Master (Flexsource operators)."""
	from estate_ops.master import MASTER_USER

	if not user or user == "Guest":
		return False
	if user in ("Administrator", MASTER_USER):
		return True
	return bool(set(ADMIN_ROLES) & set(frappe.get_roles(user)))


def refuse_on_public(user: str | None) -> bool:
	"""With the rules on: an admin-only account is refused on anything but the admin channel."""
	return enforcing() and is_admin_only(user) and not on_admin_channel()
