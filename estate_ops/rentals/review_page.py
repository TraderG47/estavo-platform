"""Rent module R4b/R4c: the renter's own page for a rent review notice, `/rent-review/<token>` (no session needed: the token opens this one notice and nothing else).

A bare visit shows only "View my notice" and records nothing (a link scanner must not count as delivery). The renter then signs in to the portal as themselves, or confirms a code
sent to the e-mail on record (`notice_gate`); only after that does the page show the rent and take Accept or Object."""
import frappe
from frappe import _

from estate_ops.rentals import notice_gate, reviews


def state(token: str) -> dict:
	return reviews.page_state(token)


def _flash(token: str, text: str):
	frappe.cache.set_value(f"rent_review_flash:{reviews._hash(token)[:16]}", text, expires_in_sec=120)


def take_flash(token: str):
	key = f"rent_review_flash:{reviews._hash(token or '-')[:16]}"
	text = frappe.cache.get_value(key)
	if text:
		frappe.cache.delete_value(key)
	return text


@frappe.whitelist(allow_guest=True, methods=["POST"])
def act(token, action=None, note="", code=None, answer=None):
	"""view (the button), send_code, verify, accept, object. A wrong link goes back to the plain refusal page."""
	try:
		review = reviews.by_token(token)
		action = action or answer  # an old form posted `answer`
		if action == "view":
			if reviews.signed_in_as_renter(review):
				reviews.confirm_opening(token, "Portal sign-in")
				notice_gate.give_proof(reviews.by_token(token))
			else:
				notice_gate.send_code(review, lambda c: reviews.deliver_code(review, c))
				_flash(token, _("We have sent a code to {0}.").format(notice_gate.masked(reviews.renter_email(review))))
		elif action == "send_code":
			notice_gate.send_code(review, lambda c: reviews.deliver_code(review, c))
			_flash(token, _("We have sent a new code."))
		elif action == "verify":
			notice_gate.verify(review, code)
			reviews.confirm_opening(token, "Code by e-mail")
			notice_gate.give_proof(reviews.by_token(token))
		elif action in ("accept", "object"):
			if not notice_gate.has_proof(review):
				frappe.throw(_("View the notice first: we need to confirm it is you."))
			reviews.respond(token, action, note, via="Renter's page")
		else:
			frappe.throw(_("Choose one of the buttons on the page."))
	except frappe.PermissionError:
		pass  # a wrong link: back to the plain refusal page
	except frappe.ValidationError as e:
		_flash(token, frappe.utils.strip_html(str(e)))
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = f"/rent-review/{token}"
