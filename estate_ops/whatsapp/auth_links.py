from urllib.parse import parse_qs, urlparse

import frappe

from estate_ops.portal import link_log


def _key_of(link: str) -> str:
	return parse_qs(urlparse(link).query)["key"][0]


def generate_login_link(email: str, redirect_to: str = None) -> str:
	"""Reuses frappe.www.login's own one-time-login-key mechanism (the same
	one behind System Settings' "Login With Email Link") so the link is
	signed, single-use (the cache key is deleted on first use), and expires
	after System Settings.login_with_email_link_expiry minutes — we just
	deliver it over WhatsApp instead of email."""
	from frappe.www.login import _generate_temporary_login_link

	expiry = frappe.get_system_settings("login_with_email_link_expiry") or 10
	link = _generate_temporary_login_link(email, expiry)
	link_log.remember(_key_of(link), link_log.WHATSAPP_LOGIN, email)
	if redirect_to:
		link += f"&redirect-to={redirect_to}"
	return link, expiry


def generate_reset_link(user_email: str) -> str:
	"""Reuses core User._reset_password()'s own reset_password_key mechanism
	(the same one Forgot Password emails normally use) — send_email=False
	so nothing goes out by mail; we deliver the link over WhatsApp instead.

	Note: this follows Frappe's own standard reset-link expiry, not an
	independent 10-minute window like LOGIN — tightening that would mean
	overriding core validation, which this does not do.
	"""
	user = frappe.get_doc("User", user_email)
	link = user._reset_password(send_email=False)
	link_log.remember(_key_of(link), link_log.WHATSAPP_RESET, user_email)
	return link
