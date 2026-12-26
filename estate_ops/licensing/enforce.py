"""What the licence state does to requests, jobs and notices (spec 9.2).

One pause, whatever the cause (Gabriel, 26 Dec): a lapsed licence (hold) and an empty credit (credit pause) do exactly the same. The
estate's staff tools are answered with the platform's hold page (HTML) or a 503 JSON error; the ESTAVO Master is never paused. Nothing a
resident or a guard does is affected: sign-in, bills, online payment, receipts, new visitor codes, the gate's verifying and logging,
the estate's resident notices (invoices, reminders, check-in notices), payment webhooks, scheduled jobs, ping and logout. The only
difference between the two is the text staff see (and the credit's own page to top up)."""

import html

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


def hold_text(path: str) -> str:
	"""Only the estate's staff are ever paused, so there is one text (the resident text of 18 Dec is gone)."""
	return core.HOLD_TEXT_DESK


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


def before_request():
	request = getattr(frappe.local, "request", None)
	if request is None:
		return
	st = api.state()
	if not (st.on_hold or st.credit in ("hold", "awaiting_prepayment")):
		return
	from estate_ops import master

	if master.is_master_session():
		return  # ESTAVO Master is never held (spec 9.2): it records payments during a pause
	if st.on_hold:
		if hold_blocks(request.path):
			raise ServiceUnavailable(response=hold_response(request.path))
	elif credit_blocks(request.path):
		raise ServiceUnavailable(response=credit_hold_response(request.path))


def payments_open() -> bool:
	return api.state().payments_open


def require_payments_open():
	"""Before a new payment session (and in the platform payment service, phase 3): closed from the cut-off."""
	if not payments_open():
		frappe.throw(core.PAYMENTS_CLOSED_TEXT, title="Online payment unavailable")

