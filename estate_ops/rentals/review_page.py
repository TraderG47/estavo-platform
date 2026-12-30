"""Rent module R4b: the renter's own page for a rent review notice, `/rent-review/<token>` (no session: the token opens this one notice and nothing else)."""
import frappe

from estate_ops.rentals import reviews


def state(token: str) -> dict:
	return reviews.page_state(token)


def opened(token: str):
	"""Showing the page is the evidence that the notice reached the renter."""
	reviews.mark_opened(token)


def _flash(token: str, text: str):
	frappe.cache.set_value(f"rent_review_flash:{reviews._hash(token)[:16]}", text, expires_in_sec=120)


def take_flash(token: str):
	key = f"rent_review_flash:{reviews._hash(token or '-')[:16]}"
	text = frappe.cache.get_value(key)
	if text:
		frappe.cache.delete_value(key)
	return text


@frappe.whitelist(allow_guest=True, methods=["POST"])
def act(token, answer=None, note=""):
	try:
		reviews.respond(token, answer, note, via="Renter's page")
	except frappe.PermissionError:
		pass  # a wrong link: back to the plain refusal page
	except frappe.ValidationError as e:
		_flash(token, frappe.utils.strip_html(str(e)))
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = f"/rent-review/{token}"
