"""NETAVO's events, forwarded by estavo-hooks (spec netavo section 7). estavo-hooks has already checked NETAVO's signature and removed duplicates; this site checks that the forward is from
estavo-hooks (signed with this site's own credential, over the timestamp, the word `netavo` and the body), keeps every event in the **ISP Event** inbox (unique on `event_id`), and acts:

| event | what ESTAVO does |
| hold.placed / hold.released / hold.completed / hold.replaced | the matching ISP Hold is brought into line; a release the NETAVO staff made, or a scope change, ends the local hold |
| hold.applied / hold.failed | the network confirmation, for placing (hold state Active) and for release (Released): only `applied` lets the resident be told; `failed` alerts the estate and Flexsource |
| service.suspended / service.restored | the status panel; "your internet is back" goes out only on `restored` |
| service.cancelled / service.ended | the link ends |   | service.customer_changed | the link is flagged for review |
| client.updated | scope removed: the links in that area are out of scope; client deactivated: new holds stop; mode, scopes or caps changed: an alert |
Unknown events are kept and ignored. A failure is recorded, answered 500 so estavo-hooks retries, and tried again from the stored copy."""
import hashlib
import hmac
import json
import time

import frappe
from frappe import _
from frappe.utils import now_datetime

from estate_ops import roles
from estate_ops.netavo import notices, service

EVENT, HOLD, LINK = "ISP Event", "ISP Hold", "ISP Service Link"
SKEW = 300
STAFF_TRIGGERS = ("staff", "client_deactivated")


def signature_ok(raw: bytes, ts: str, sig: str, now: float | None = None) -> bool:
	token = frappe.conf.get("estavo_hooks_token") or ""
	if not token or not ts or not sig:
		return False
	try:
		if abs((now or time.time()) - int(ts)) > SKEW:
			return False
	except ValueError:
		return False
	return hmac.compare_digest(hmac.new(token.encode(), f"{ts}.netavo.".encode() + raw, hashlib.sha256).hexdigest(), sig.strip().lower())


@frappe.whitelist(allow_guest=True, methods=["POST"])
def event():
	"""POST /api/method/estate_ops.netavo.webhook.event, from estavo-hooks only. Anything unsigned is a 404."""
	status, detail = handle(frappe.request.get_data() or b"", frappe.get_request_header("X-Estavo-Timestamp") or "", frappe.get_request_header("X-Estavo-Signature") or "",
	                        frappe.get_request_header("X-Estavo-Replay") or "")
	frappe.local.response["http_status_code"] = status
	return {"status": "ok" if status < 400 else "error", "detail": detail}


def handle(raw: bytes, ts: str, sig: str, replay: str = "") -> tuple:
	if not signature_ok(raw, ts, sig):
		return 404, "not found"
	try:
		payload = json.loads(raw.decode("utf-8"))
		event_id = str(payload["event_id"])
		kind = str(payload.get("type") or "")[:80]
	except Exception:
		return 400, "bad payload"
	if not isinstance(payload, dict):
		return 400, "bad payload"
	row = frappe.db.get_value(EVENT, event_id, ["status"], as_dict=True)
	if row and row.status != "Failed":
		return 200, "duplicate"
	company = (frappe.get_all("Company", pluck="name", limit=1) or [None])[0]
	if not row:
		frappe.get_doc({"doctype": EVENT, "event_id": event_id, "company": company, "event_type": kind, "received_on": now_datetime(), "replay": replay[:80], "payload": raw.decode("utf-8", "replace"),
		                "status": "Processed"}).insert(ignore_permissions=True)
	frappe.db.savepoint("isp_event")  # what a failing handler half-did is undone; the inbox row (and its Failed status) is kept
	try:
		handler = HANDLERS.get(kind)
		note = handler(payload, payload.get("data") if isinstance(payload.get("data"), dict) else {}) if handler else "ignored: not an event ESTAVO acts on"
		frappe.db.set_value(EVENT, event_id, {"status": "Processed" if handler else "Ignored", "note": (note or "")[:500]}, update_modified=False)
		return 200, "ok"
	except Exception as e:
		frappe.db.rollback(save_point="isp_event")
		frappe.db.set_value(EVENT, event_id, {"status": "Failed", "note": f"{type(e).__name__}: {e}"[:500]}, update_modified=False)
		frappe.log_error(title="NETAVO event could not be processed", message=f"{event_id} {kind}\n{frappe.get_traceback()}")
		if not frappe.flags.in_test:  # a 500 is answered, so the request would roll back: the Failed row must survive for the retry
			frappe.db.commit()
		return 500, "failed"


# -- helpers -----------------------------------------------------------------------------------------------------------------------------------
def _hold(payload: dict, data: dict):
	"""The ISP Hold an event is about: by our own reference (client_reference is the hold's name), else by NETAVO's hold id."""
	ref = payload.get("client_reference") or data.get("client_reference")
	hid = payload.get("hold_id") or data.get("hold_id")
	name = (ref and frappe.db.exists(HOLD, ref)) or (hid and frappe.db.get_value(HOLD, {"hold_id": hid}, "name"))
	return frappe.get_doc(HOLD, name) if name else None


def _link_of(data: dict, payload: dict | None = None):
	sid = data.get("service_id") or (payload or {}).get("service_id")
	name = sid and frappe.db.get_value(LINK, {"service_id": sid, "active": 1}, "name")
	return frappe.get_doc(LINK, name) if name else None


def alert(company, subject: str, detail: str):
	"""The estate's President and Administrators, and Flexsource: something for a person to look at. Sent whatever the notifications switch says (a staff alert)."""
	from estate_ops.whatsapp import notify

	to = [frappe.db.get_value("User", u, "email") for u in roles.users_with((roles.PRESIDENT, roles.ADMIN))]
	notify.send_staff_email("netavo_alert", company, to, subject, f"<p>{frappe.utils.escape_html(detail)}</p>", alert=True)
	flex = frappe.conf.get("estavo_alert_email")
	if flex:
		try:
			from estate_ops import mailsetup

			frappe.sendmail(recipients=[flex], sender=mailsetup.sender("alerts"), subject=f"ESTAVO {frappe.local.site}: {subject}", message=f"<p>{frappe.utils.escape_html(detail)}</p>", now=True)
		except Exception:
			frappe.log_error(title="NETAVO alert to Flexsource not sent", message=subject)


# -- hold events -------------------------------------------------------------------------------------------------------------------------------
def on_hold_placed(payload, data):
	hold = _hold(payload, data)
	if not hold:
		return "no ESTAVO hold with this reference: nothing to update"
	frappe.db.set_value(HOLD, hold.name, {"hold_id": hold.hold_id or payload.get("hold_id") or data.get("hold_id") or "", "network_state": data.get("network_state") or hold.network_state or ""}, update_modified=False)
	return f"{hold.name}: placed on NETAVO"


def on_hold_ended(payload, data):
	"""hold.released (the request was accepted: ESTAVO's hold is released at once; the resident is not told yet) and hold.completed (an expiry, or the ISP's staff ended it)."""
	hold = _hold(payload, data)
	if not hold:
		return "no ESTAVO hold with this reference: nothing to update"
	trigger = data.get("release_trigger") or ""
	if hold.state in ("Released", "Refused", "Failed"):
		return f"{hold.name}: already {hold.state.lower()}"
	note = f"ended on NETAVO's side ({trigger or data.get('state') or 'released'})"
	if trigger == "scope_removed":
		note = "ended by the ISP: scope removed"
	values = {"state": "Released", "released_on": now_datetime(), "release_note": hold.release_note or note}
	if trigger in STAFF_TRIGGERS or (data.get("state") == "converted_to_staff"):
		values["not_ours_since"] = now_datetime()
	frappe.db.set_value(HOLD, hold.name, values, update_modified=False)
	return f"{hold.name}: {note}"


def on_hold_replaced(payload, data):
	hold = _hold(payload, data)
	if hold and data.get("type") in service.TYPES:
		frappe.db.set_value(HOLD, hold.name, {"hold_type": data["type"], "mode": data.get("mode") or hold.mode}, update_modified=False)
		return f"{hold.name}: converted to {data['type']}"
	return "no ESTAVO hold with this reference: nothing to update"


def on_hold_applied(payload, data):
	hold = _hold(payload, data)
	if not hold:
		return "no ESTAVO hold with this reference: nothing to update"
	if hold.state == "Pending":  # the answer to our request was lost, but NETAVO has it: the hold is active (the outbox retry, with the same key, changes nothing)
		frappe.db.set_value(HOLD, hold.name, {"state": "Active", "hold_id": hold.hold_id or payload.get("hold_id") or data.get("hold_id") or "", "placed_on": now_datetime()}, update_modified=False)
		hold.state = "Active"
	if hold.state == "Active":  # placing
		frappe.db.set_value(HOLD, hold.name, {"network_state": "applied", "network_applied_on": now_datetime(), "problem": ""}, update_modified=False)
		out = notices.send_pending(hold.company)
		return f"{hold.name}: applied on the network" + (" (resident told)" if out.get("off") else "")
	if hold.state == "Released":  # release
		frappe.db.set_value(HOLD, hold.name, {"release_network": "Applied", "network_state": "applied"}, update_modified=False)
		return f"{hold.name}: release applied on the network"
	return f"{hold.name}: applied, but the hold is {hold.state.lower()}: noted"


def on_hold_failed(payload, data):
	hold = _hold(payload, data)
	if not hold:
		return "no ESTAVO hold with this reference: nothing to update"
	why = str(data.get("failure_reason") or data.get("network_error") or "the network did not confirm")[:300]
	if hold.state == "Active":  # placing: the estate and Flexsource are told, the resident is told nothing
		frappe.db.set_value(HOLD, hold.name, {"network_state": "failed", "problem": f"not applied on the network: {why}"}, update_modified=False)
		alert(hold.company, "An internet hold was not applied on the network", f"The hold {hold.name} on {hold.unit} was accepted by NETAVO but not applied on the network ({why}). The resident has not been told anything.")
		return f"{hold.name}: not applied on the network; estate and Flexsource alerted"
	if hold.state == "Released":  # release: the hold stays released; NETAVO keeps retrying and alerts its own staff
		frappe.db.set_value(HOLD, hold.name, {"release_network": "Not yet applied", "problem": f"release not yet applied on the network: {why}"}, update_modified=False)
		frappe.db.set_value(LINK, hold.link, {"review_note": f"Release of {hold.name} is not yet applied on the network."}, update_modified=False)
		return f"{hold.name}: release not yet applied on the network; listed in the nightly reconciliation"
	return f"{hold.name}: failed, but the hold is {hold.state.lower()}: noted"


# -- service events ----------------------------------------------------------------------------------------------------------------------------
def on_service_status(payload, data):
	link = _link_of(data, payload)
	if not link:
		return "no active link for this service"
	service._apply_status(link, data if data.get("service_id") else {**data, "service_id": link.service_id})
	return f"{link.name}: status {data.get('effective_status') or data.get('status') or 'updated'}"


def on_service_restored(payload, data):
	link = _link_of(data, payload)
	if not link:
		return "no active link for this service"
	service._apply_status(link, data)
	if (data.get("effective_status") or data.get("status")) not in (None, "active"):  # restored for one reason, still off for another: no "back" notice
		return f"{link.name}: restored, but the status is {data.get('effective_status')}: no notice"
	out = notices.send_pending(link.company)
	return f"{link.name}: back on" + (" (resident told)" if out.get("back") else "")


def on_service_ended(payload, data):
	link = _link_of(data, payload)
	if not link:
		return "no active link for this service"
	for name in frappe.get_all(HOLD, filters={"link": link.name, "state": ["in", ("Pending", "Active", "Awaiting Approval")]}, pluck="name"):
		frappe.db.set_value(HOLD, name, {"state": "Released", "released_on": now_datetime(), "release_note": "the service ended on NETAVO"}, update_modified=False)
	frappe.db.set_value(LINK, link.name, {"active": 0, "unlinked_on": now_datetime(), "unlink_reason": f"ended by the ISP ({payload.get('type')})"}, update_modified=False)
	return f"{link.name}: the service ended; link closed"


def on_customer_changed(payload, data):
	link = _link_of(data, payload)
	if not link:
		return "no active link for this service"
	frappe.db.set_value(LINK, link.name, {"needs_review": 1, "review_note": "The ISP says the customer on this service changed: check that it is still this unit's resident."}, update_modified=False)
	return f"{link.name}: flagged for review"


# -- client.updated ----------------------------------------------------------------------------------------------------------------------------
def _codes(changes: list, field: str, key: str) -> set:
	"""Codes added or removed in a data_scope change; items are {kind, code, name} and are matched on kind AND code together (a code is unique only within its kind)."""
	out = set()
	for ch in changes:
		if ch.get("field") == field:
			out |= {(i.get("kind"), str(i.get("code"))) for i in ch.get(key) or [] if isinstance(i, dict)}
	return out


def on_client_updated(payload, data):
	changes = [c for c in data.get("changes") or [] if isinstance(c, dict)]
	company = (frappe.get_all("Company", pluck="name", limit=1) or [None])[0]
	notes = []
	removed, added = _codes(changes, "data_scope", "removed"), _codes(changes, "data_scope", "added")
	n = 0
	for kind, code in removed:
		field = "estate_code" if kind == "estate" else "area_code" if kind in ("block", "area") else None
		if not field:
			continue  # customer flags and explicit lists are not tied to a link's codes
		for name in frappe.get_all(LINK, filters={"active": 1, field: code}, pluck="name"):
			frappe.db.set_value(LINK, name, "out_of_scope", 1, update_modified=False)
			n += 1
	for kind, code in added:  # back in scope again
		field = "estate_code" if kind == "estate" else "area_code" if kind in ("block", "area") else None
		for name in (frappe.get_all(LINK, filters={"active": 1, field: code, "out_of_scope": 1}, pluck="name") if field else []):
			frappe.db.set_value(LINK, name, "out_of_scope", 0, update_modified=False)
	if removed:
		notes.append(f"{n} link(s) out of scope")
	if n:
		alert(company, "The internet provider changed this estate's scope", f"{n} linked unit(s) are now out of scope: no rules, payments or holds will touch them. Removed: {', '.join(f'{k} {c}' for k, c in sorted(removed))}.")
	if added:
		notes.append("added codes are offered to the auto-map preview")
	for ch in changes:
		if ch.get("field") in ("active", "status", "deactivated"):
			new = ch.get("new")
			gone = new is True if ch["field"] == "deactivated" else new in (False, "inactive", "deactivated", "disabled")
			if gone:
				frappe.db.set_default(service.CLIENT_DEACTIVATED, "1")
				notes.append("client deactivated by the ISP: new holds stopped")
				alert(company, "The internet provider deactivated this estate's connection", "No new holds can be placed. Releases still go through.")
			else:
				frappe.db.set_default(service.CLIENT_DEACTIVATED, "")
				notes.append("client active again")
	if data.get("active") is False:
		frappe.db.set_default(service.CLIENT_DEACTIVATED, "1")
	touched = [c.get("field") for c in changes if c.get("field") in ("collection_mode", "scopes", "caps", "allowed_reason_codes", "allowed_billing_modes")]
	if touched:
		notes.append(f"changed: {', '.join(touched)}")
		alert(company, "The internet provider changed this estate's connection settings", f"NETAVO changed {', '.join(touched)}. Flexsource will check the connection; collection stays off.")
	return "; ".join(notes) or "no change ESTAVO acts on"


HANDLERS = {
	"hold.placed": on_hold_placed, "hold.released": on_hold_ended, "hold.completed": on_hold_ended, "hold.replaced": on_hold_replaced, "hold.applied": on_hold_applied, "hold.failed": on_hold_failed,
	"service.suspended": on_service_status, "service.restored": on_service_restored, "service.cancelled": on_service_ended, "service.ended": on_service_ended,
	"service.customer_changed": on_customer_changed, "client.updated": on_client_updated,
}
