"""What the licence state does to requests, jobs and notices (spec 9.2).

Hold (Gabriel, 26 Dec): the estate's staff tools are answered with the platform's hold page (HTML) or a 503 JSON error, and
no new access code can be created. Residents are not affected (they sign in, see their bills, pay and get receipts, exactly as
on an empty credit), and neither are payment webhooks (recorded, no notices), the gate (it keeps verifying issued codes and
logging entries), ping and logout. Notices stop: e-mail is muted and new Email Queue rows are marked as not sent; WhatsApp refuses in its
guard. The one exception is a payment receipt to the resident (receipt_on_hold). Scheduled jobs stop except billing
and payment recording (scheduler.py)."""

import html
from contextlib import contextmanager

import frappe
from werkzeug.exceptions import ServiceUnavailable
from werkzeug.wrappers import Response

from estate_ops import roles
from estate_ops.licensing import api, core

# What still answers on hold (spec 9.2). Exact paths only: anything else is refused.
HOLD_ALLOWED_METHODS = frozenset({
	"ping",
	"logout",
	# payment webhooks: verified and recorded with no notices, so no money goes unrecorded
	"estate_ops.payments.hooks_client.event",  # Paystack's events, forwarded and signed by estavo-hooks
	# Meta's webhook keeps answering so Meta does not disable it; every reply is refused by the WhatsApp guard
	"estate_ops.whatsapp.webhook.meta_webhook",
	# the gate keeps verifying the codes already issued and logging entries (Gabriel, 26 Dec): residents' security is not part of the
	# pressure. Issuing new codes (WhatsApp, the portal) and every staff tool stay blocked, and notices stay stopped.
	"estate_ops.access.gate.gate_options",
	"estate_ops.access.gate.lookup",
	"estate_ops.access.gate.check_in",
	"estate_ops.access.gate.exit_check",
	"estate_ops.access.gate.record_departure",
	"estate_ops.gate.redeem_key",
	"estate_ops.gate.end_shift",
})
HOLD_ALLOWED_PAGES = frozenset({"/gate"})
DESK_PREFIXES = ("/app", "/desk")  # a signed-out visitor elsewhere (/login included) may be a resident


def _allowed(path: str) -> bool:
	path = path.rstrip("/") or "/"
	if path in HOLD_ALLOWED_PAGES:
		return True
	prefix = "/api/method/"
	return path.startswith(prefix) and path[len(prefix):] in HOLD_ALLOWED_METHODS


def _is_desk_user() -> bool:
	user = frappe.session.user
	return user != "Guest" and frappe.get_cached_value("User", user, "user_type") == "System User"


def hold_text(path: str) -> str:
	if _is_desk_user() or (frappe.session.user == "Guest" and path.startswith(DESK_PREFIXES)):
		return core.HOLD_TEXT_DESK
	return core.HOLD_TEXT_RESIDENT


HOLD_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">
<title>Service on hold</title>
<style>body{{margin:0;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#f6f7f9;color:#1f2937;
display:flex;min-height:100vh;align-items:center;justify-content:center}}main{{max-width:30rem;margin:1.5rem;padding:2rem;
background:#fff;border-radius:12px;box-shadow:0 1px 3px rgba(0,0,0,.08);text-align:center}}h1{{font-size:1.1rem;
margin:0 0 .75rem}}p{{line-height:1.5;margin:0}}small{{display:block;margin-top:1.5rem;color:#9ca3af}}</style></head>
<body><main><h1>Service on hold</h1><p>{text}</p><small>ESTAVO</small></main></body></html>"""


def hold_response(path: str) -> Response:
	text = hold_text(path)
	if path.startswith("/api/"):
		resp = Response(frappe.as_json({"exc_type": "ServiceOnHold", "message": text, "estavo_hold": True}),
		                status=503, content_type="application/json")
	else:
		resp = Response(HOLD_PAGE.format(text=html.escape(text)), status=503, content_type="text/html; charset=utf-8")
	resp.headers["Cache-Control"] = "no-store"
	resp.headers["Retry-After"] = "3600"
	return resp


STAFF_ROLES = ("System Manager", *roles.DESK_ROLES)  # the estate's desk staff (the gate role is not among them)


def credit_hold_response(path: str) -> Response:
	"""The staff-only pause of an empty credit (spec 4.5): the same shape as the hold page, with its own text, 503."""
	st = api.state()
	text = core.CREDIT_AWAITING_TEXT if st.credit == "awaiting_prepayment" else core.CREDIT_HOLD_TEXT
	if path.startswith("/api/"):
		resp = Response(frappe.as_json({"exc_type": "ServiceOnHold", "message": text, "estavo_credit_hold": True}), status=503, content_type="application/json")
	else:
		page = HOLD_PAGE.format(text=html.escape(text)).replace("Service on hold", "Staff tools paused")
		page = page.replace("</p><small>", '</p><p style="margin-top:1rem"><a href="/subscription-credit">Top up the prepaid subscription credit</a></p><small>')
		resp = Response(page, status=503, content_type="text/html; charset=utf-8")
	resp.headers["Cache-Control"] = "no-store"
	resp.headers["Retry-After"] = "3600"
	return resp


CREDIT_ALLOWED_PAGES = frozenset({"/subscription-credit"})
CREDIT_ALLOWED_METHODS = frozenset({"estate_ops.licensing.credit.quote", "estate_ops.licensing.credit.start", "estate_ops.licensing.credit.status"})


def _credit_allowed(path: str) -> bool:
	"""What still answers to the estate's staff while the credit pauses their tools: the page that tops it up, and the three methods behind it."""
	path = path.rstrip("/") or "/"
	prefix = "/api/method/"
	return path in CREDIT_ALLOWED_PAGES or (path.startswith(prefix) and path[len(prefix):] in CREDIT_ALLOWED_METHODS)


def credit_blocks(path: str) -> bool:
	"""With the credit empty or the onboarding prepayment still due, the estate's staff are paused; the Master, residents, landlords, the
	gate, payment webhooks and the pay pages are not."""
	from estate_ops import master

	if master.is_master_session() or _allowed(path) or _credit_allowed(path):
		return False
	user = frappe.session.user
	if user == "Guest":
		return path.startswith(DESK_PREFIXES)
	return bool(set(frappe.get_roles(user)) & set(STAFF_ROLES))


def hold_blocks(path: str) -> bool:
	"""On a licence hold only the estate's staff are paused: a resident, a landlord or a visitor to the pay pages is not, and neither is
	the gate or a payment webhook."""
	if _allowed(path):
		return False
	user = frappe.session.user
	if user == "Guest":
		return path.startswith(DESK_PREFIXES)
	return bool(set(frappe.get_roles(user)) & set(STAFF_ROLES))


NEW_CODES_ON_HOLD_TEXT = "New access codes are temporarily unavailable. Please contact your estate management."


def refuse_new_codes_on_hold():
	"""Q62: a licence hold blocks creating new access codes, for everyone but the ESTAVO Master. Codes already issued keep working at the gate."""
	from estate_ops import master

	if api.state().on_hold and not master.is_master_session():
		frappe.throw(NEW_CODES_ON_HOLD_TEXT, title="Access codes unavailable")


def before_request():
	request = getattr(frappe.local, "request", None)
	if request is None:
		return
	st = api.state()
	if not st.on_hold:
		if st.credit in ("hold", "awaiting_prepayment") and credit_blocks(request.path):
			raise ServiceUnavailable(response=credit_hold_response(request.path))
		return
	frappe.flags.mute_emails = True
	from estate_ops import master

	if master.is_master_session():
		return  # ESTAVO Master is never held (spec 9.2): it records payments during hold
	if hold_blocks(request.path):
		raise ServiceUnavailable(response=hold_response(request.path))


def before_job(method=None, kwargs=None, transaction_type=None):
	if api.state().on_hold:
		frappe.flags.mute_emails = True


def email_queue_before_insert(doc, method=None):
	"""Notices stop on hold: an e-mail queued now is marked as not sent, so it never goes out after a renewal
	(a payment receipt sent inside receipt_on_hold excepted)."""
	if api.state().on_hold and not frappe.flags.estavo_hold_receipt:
		doc.status = "Error"
		doc.error = "Not sent: ESTAVO licence on hold."


class ServiceOnHold(Exception):
	"""Raised by the WhatsApp guard on hold: nothing is sent."""


NOTICES_STOPPED_REASON = "ESTAVO licence on hold"


def notices_stopped() -> bool:
	return api.state().on_hold and not frappe.flags.estavo_hold_receipt


@contextmanager
def receipt_on_hold():
	"""Spec 9.2 (Gabriel, 19 Dec): a payment receipt to the resident is the one notice that goes out during hold.
	Inside this block the notice guards let it through and its e-mail is sent at once, unmuted (the queue's own
	flush job stays muted on hold). Every other notice stays blocked. Yields whether the site is on hold."""
	held = api.state().on_hold
	before = (frappe.flags.estavo_hold_receipt, frappe.flags.mute_emails)
	frappe.flags.estavo_hold_receipt = held
	if held:
		frappe.flags.mute_emails = False
	try:
		yield held
	finally:
		frappe.flags.estavo_hold_receipt, frappe.flags.mute_emails = before


def payments_open() -> bool:
	return api.state().payments_open


def require_payments_open():
	"""Before a new payment session (and in the platform payment service, phase 3): closed from the cut-off."""
	if not payments_open():
		frappe.throw(core.PAYMENTS_CLOSED_TEXT, title="Online payment unavailable")

