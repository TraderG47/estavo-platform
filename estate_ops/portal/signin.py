"""Every failed password sign-in answers in the same words, whether or not the account exists or has a password.

Frappe's LoginManager.fail() is the one place all of them pass through; the wrapper adds our message to the answer
(the sign-in page shows the server messages) and leaves the rest of Frappe's handling, and its log, as it was."""

import functools

import frappe

ESTATE_WHATSAPP = "+234 707 200 0089"
_MARK = "_estate_signin_message"


def landlord_portal_on() -> bool:
	"""On for any estate (the sign-in page does not know which estate the person belongs to)."""
	from estate_ops.utils import lifecycle

	return any(lifecycle.is_enabled(company, "enable_landlord_portal") for company in frappe.get_all("Company", pluck="name"))


def failed_message() -> str:
	who = "Primary residents, deputies and landlords" if landlord_portal_on() else "Primary residents and deputies"
	return (f"Invalid login. If you've never set a password, use \"Login with Email Link\". "
		f"{who} can also send LOGIN or RESET to the estate WhatsApp number {ESTATE_WHATSAPP}.")


def install():
	from frappe.auth import LoginManager

	if getattr(LoginManager.fail, _MARK, False):
		return
	original = LoginManager.fail

	@functools.wraps(original)
	def fail(self, message, user=None):
		try:
			if frappe.form_dict.get("cmd") == "login" or getattr(getattr(frappe.local, "request", None), "path", "") == "/api/method/login":
				frappe.msgprint(failed_message(), indicator="red", title="Sign-in failed")
		except Exception:
			frappe.log_error(title="Sign-in message not added")
		return original(self, message, user=user)

	setattr(fail, _MARK, True)
	LoginManager.fail = fail
