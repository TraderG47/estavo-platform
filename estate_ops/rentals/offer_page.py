"""Rent module R4d: the renter's own page for a renewal offer, `/renewal-offer/<token>`. Same gate as the rent review page: a bare visit shows only "View my notice" and records nothing."""
import frappe
from frappe import _

from estate_ops.rentals import notice_gate, offers, reviews


def state(token: str) -> dict:
	return offers.page_state(token)


def _flash(token: str, text: str):
	frappe.cache.set_value(f"renewal_offer_flash:{reviews._hash(token)[:16]}", text, expires_in_sec=120)


def take_flash(token: str):
	key = f"renewal_offer_flash:{reviews._hash(token or '-')[:16]}"
	text = frappe.cache.get_value(key)
	if text:
		frappe.cache.delete_value(key)
	return text


@frappe.whitelist(allow_guest=True, methods=["POST"])
def act(token, action=None, note="", code=None):
	"""view, send_code, verify, accept, decline."""
	try:
		doc = offers.by_token(token)
		if action == "view":
			if reviews.signed_in_as_renter(doc):
				offers.confirm_opening(token, "Portal sign-in")
				notice_gate.give_proof(offers.by_token(token))
			else:
				notice_gate.send_code(doc, lambda c: reviews.deliver_code(doc, c))
				_flash(token, _("We have sent a code to {0}.").format(notice_gate.masked(reviews.renter_email(doc))))
		elif action == "send_code":
			notice_gate.send_code(doc, lambda c: reviews.deliver_code(doc, c))
			_flash(token, _("We have sent a new code."))
		elif action == "verify":
			notice_gate.verify(doc, code)
			offers.confirm_opening(token, "Code by e-mail")
			notice_gate.give_proof(offers.by_token(token))
		elif action in ("accept", "decline"):
			if not notice_gate.has_proof(doc):
				frappe.throw(_("View the offer first: we need to confirm it is you."))
			offers.respond(token, action, note, via="Renter's page")
		else:
			frappe.throw(_("Choose one of the buttons on the page."))
	except frappe.PermissionError:
		pass  # a wrong link: back to the plain refusal page
	except frappe.ValidationError as e:
		_flash(token, frappe.utils.strip_html(str(e)))
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = f"/renewal-offer/{token}"
