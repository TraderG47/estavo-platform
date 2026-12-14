"""Short LOGIN links: /l/<token> redirects to Frappe's own one-time login link. The token lives no longer than that
link, which stays the thing that is single use: opening /l/<token> again only reaches a spent key."""

import secrets

import frappe

PREFIX = "estate_ops:short_login:"


def shorten(link: str, minutes: int) -> str:
	token = secrets.token_urlsafe(18)
	frappe.cache.set_value(PREFIX + token, link, expires_in_sec=int(minutes) * 60)
	return f"{frappe.utils.get_url()}/l/{token}"


def target(token: str | None) -> str | None:
	return frappe.cache.get_value(PREFIX + token) if token else None
