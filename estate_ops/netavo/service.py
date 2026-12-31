"""NETAVO release 1: service links, status, and ESTAVO's own holds (mode `none`: no collection of internet bills).

* A **link** ties one unit to one NETAVO service (single, with a lookup preview first). A unit has at most one active link and a service is linked to at most one unit.
* The **status** (effective status, every suspension reason, paid-until, online, plan) is read from NETAVO and kept on the link: refreshed on demand and by the daily job.
* A **hold** is ESTAVO's own, always with a reason: pause or suspend by the Estate Administrator or President (at least 10 characters of reason; an attachment for `legal` and `security`),
  terminate by the President only with an attachment. A dry run is shown before the hold is placed. Releasing releases ESTAVO's own hold only, with a reason.
* **Pause**: the kill switch (the Master, in the site configuration) or the licence pause (a lapsed licence, an empty credit: one pause rule) stops NEW holds; releases still go through.
* A call that cannot reach NETAVO (network, 5xx, 429) goes to the **outbox** and is retried with the same idempotency key, so a repeat is never a second hold.
* The daily job retries the outbox, reconciles every active hold with NETAVO (`GET /services/{id}/holds`), refreshes statuses, and winds down (releases every hold) for an estate whose service is switched off.
* Webhooks, the rules engine (automatic holds), resident notices and the collection modes are later releases (spec 16): this one has no automatic holds at all."""
import json

import frappe
from frappe import _
from frappe.utils import add_to_date, getdate, now_datetime

from estate_ops import roles, services
from estate_ops.netavo import api, notices

LINK, HOLD, OUTBOX = "ISP Service Link", "ISP Hold", "ISP Outbox"
SERVICE = "isp_netavo"
TYPES = ("pause", "suspend", "terminate")
MODES = ("full_suspend", "walled_garden", "reduced_speed")
REASON_CODES = ("estate_dues_unpaid", "estate_fine_unpaid", "estate_access_hold", "vacated", "owner_request", "community_request", "security", "maintenance", "legal", "customer_request", "other")
NEEDS_ATTACHMENT = ("legal", "security")
MANAGE = (roles.PRESIDENT, roles.ADMIN)
MAX_TRIES = 8
CLIENT_DEACTIVATED = "netavo_client_deactivated"  # a site default: set by the client.updated event when NETAVO's staff deactivate the client, cleared when they reactivate it
IN_PROGRESS = ("Pending", "Active", "Awaiting Approval")


def _manage():
	frappe.only_for(MANAGE + ("System Manager",))


def enabled(company: str | None) -> bool:
	return bool(company and services.service_enabled(company, SERVICE))


def client(company):
	return api.client_for(company)


# -- pause ---------------------------------------------------------------------------------------------------------------------------------
def paused_reason() -> str | None:
	"""Why NEW holds are refused right now, or None. The kill switch is the Master's (site configuration); a licence hold or an empty credit is the one pause rule."""
	if frappe.conf.get("netavo_paused"):
		return _("Flexsource has paused holds for this estate. Releases still go through.")
	if frappe.db.get_default(CLIENT_DEACTIVATED):
		return _("The internet provider has deactivated this estate's connection, so no new holds can be placed. Releases still go through.")
	from estate_ops.licensing import api as licence

	st = licence.state()
	if st.on_hold or st.credit in ("hold", "awaiting_prepayment"):
		return _("The estate's ESTAVO licence or prepaid credit is paused, so no new holds can be placed. Releases still go through.")
	return None


# -- links -----------------------------------------------------------------------------------------------------------------------------------
@frappe.whitelist()
def lookup(unit: str, username: str = "", ipv4: str = "") -> dict:
	"""Preview: which NETAVO service holds this identifier. Nothing is linked."""
	_manage()
	company = frappe.db.get_value("Unit", unit, "company")
	if not enabled(company):
		frappe.throw(_("ISP integration is not switched on for this estate."))
	identifier = {k: v for k, v in (("username", username.strip()), ("ipv4", ipv4.strip())) if v}
	if not identifier:
		frappe.throw(_("Give a username or an IPv4 address to look up."))
	try:
		svc = client(company).lookup(**identifier)
	except api.NetavoError as e:
		frappe.throw(_("NETAVO could not find it: {0}").format(e.code or e.status))
	return _summary(svc)


def _summary(svc: dict) -> dict:
	return {"service_id": svc.get("service_id"), "customer_name": svc.get("customer_name"), "plan": svc.get("plan"), "status": svc.get("effective_status") or svc.get("status"),
	        "username": svc.get("pppoe_username"), "address": svc.get("address")}


def _apply_status(link, svc: dict):
	reasons = "; ".join(f"{r.get('source')}{(' (' + r['reason_code'] + ')') if r.get('reason_code') else ''}" for r in svc.get("suspension_reasons") or [])
	frappe.db.set_value(LINK, link.name, {"customer_name": svc.get("customer_name") or "", "username": svc.get("pppoe_username") or "", "plan": svc.get("plan") or "", "status": svc.get("status") or "", "estate_code": svc.get("estate_code") or "", "area_code": svc.get("area_code") or "",
	                    "effective_status": svc.get("effective_status") or svc.get("status") or "", "suspension_reasons": reasons, "paid_until": svc.get("paid_until") or "",
	                    "online": 1 if svc.get("online") else 0, "last_seen": svc.get("last_seen") or "", "last_synced": now_datetime()}, update_modified=False)


@frappe.whitelist(methods=["POST"])
def link_unit(unit: str, service_id: str) -> str:
	"""Link a unit to a NETAVO service (confirmed with NETAVO first). One active link per unit and per service."""
	_manage()
	company = frappe.db.get_value("Unit", unit, "company")
	if not enabled(company):
		frappe.throw(_("ISP integration is not switched on for this estate."))
	if frappe.db.exists(LINK, {"unit": unit, "active": 1}):
		frappe.throw(_("This unit is already linked to an internet service: unlink it first."))
	other = frappe.db.get_value(LINK, {"service_id": service_id, "active": 1}, "unit")
	if other:
		frappe.throw(_("That service is already linked to {0}.").format(other))
	try:
		svc = client(company).service(service_id)
	except api.NetavoError as e:
		frappe.throw(_("NETAVO does not know that service ({0}).").format(e.code or e.status))
	link = frappe.get_doc({"doctype": LINK, "unit": unit, "company": company, "service_id": service_id, "active": 1, "linked_by": frappe.session.user, "linked_on": now_datetime()})
	link.insert(ignore_permissions=True)
	_apply_status(link, svc)
	return link.name


@frappe.whitelist(methods=["POST"])
def unlink(name: str, reason: str) -> str:
	_manage()
	link = frappe.get_doc(LINK, name)
	if not link.active:
		frappe.throw(_("This link is already removed."))
	if len((reason or "").strip()) < 3:
		frappe.throw(_("Give a reason."))
	if frappe.db.exists(HOLD, {"link": name, "state": ["in", ("Pending", "Active")]}):
		frappe.throw(_("Release ESTAVO's hold on this service before unlinking it."))
	frappe.db.set_value(LINK, name, {"active": 0, "unlinked_on": now_datetime(), "unlink_reason": reason.strip()}, update_modified=False)
	return name


@frappe.whitelist()
def refresh(unit: str) -> dict:
	"""The status panel's data, refreshed from NETAVO (staff with access to the unit may look)."""
	roles.require(MANAGE + (roles.OFFICE,), _("Only the President, Administrator and Estate Office see a unit's internet status."))
	link = frappe.get_doc(LINK, frappe.db.get_value(LINK, {"unit": unit, "active": 1}))
	try:
		_apply_status(link, client(link.company).service(link.service_id))
	except api.NetavoError as e:
		frappe.msgprint(_("NETAVO could not be reached ({0}): showing what was last seen.").format(e.code or e.status), alert=True)
	return panel(unit)


def panel(unit: str) -> dict:
	link = frappe.db.get_value(LINK, {"unit": unit, "active": 1}, ["name", "service_id", "customer_name", "username", "plan", "status", "effective_status", "suspension_reasons", "paid_until", "online", "last_seen", "last_synced"], as_dict=True)
	if not link:
		return {"linked": False}
	holds = frappe.get_all(HOLD, filters={"link": link.name}, fields=["name", "hold_type", "reason_code", "reason", "state", "network_state", "source", "requested_by", "placed_on", "released_by", "released_on", "problem"], order_by="creation desc", limit=50)
	return {"linked": True, **link, "holds": holds, "paused": paused_reason(), "active_hold": next((h for h in holds if h.state in IN_PROGRESS), None)}


# -- holds -----------------------------------------------------------------------------------------------------------------------------------
def _check_hold(unit_company, hold_type, mode, reason_code, reason, attachment):
	if hold_type not in TYPES or mode not in MODES or reason_code not in REASON_CODES:
		frappe.throw(_("Choose the type, the mode and the reason code from the lists."))
	if len((reason or "").strip()) < 10:
		frappe.throw(_("Give the reason in words (at least 10 characters): the resident's service goes off because of it."))
	if reason_code in NEEDS_ATTACHMENT and not attachment:
		frappe.throw(_("A hold for {0} needs an attachment (the evidence).").format(reason_code))
	if hold_type == "terminate":
		if roles.PRESIDENT not in roles.roles_of() and frappe.session.user != "Administrator":
			frappe.throw(_("Only the Estate President may terminate a service."), frappe.PermissionError)
		if not attachment:
			frappe.throw(_("Terminating a service needs an attachment (the decision)."))


@frappe.whitelist(methods=["POST"])
def place_hold(unit: str, hold_type: str, mode: str, reason_code: str, reason: str, attachment: str = "", ends_at: str | None = None, dry_run: int = 0, source: str = "Manual") -> dict:
	"""A manual hold. With dry_run, NETAVO says what it would do and nothing is created. New holds are refused while paused."""
	_manage()
	link_name = frappe.db.get_value(LINK, {"unit": unit, "active": 1})
	if not link_name:
		frappe.throw(_("This unit is not linked to an internet service."))
	link = frappe.get_doc(LINK, link_name)
	if not enabled(link.company):
		frappe.throw(_("ISP integration is not switched on for this estate."))
	_check_hold(link.company, hold_type, mode, reason_code, reason, attachment)
	why = paused_reason()
	if why:
		frappe.throw(why)
	if frappe.db.exists(HOLD, {"link": link.name, "state": ["in", IN_PROGRESS]}):
		frappe.throw(_("ESTAVO already holds this service, or a hold is waiting for approval: release or settle that first."))
	body = {"type": hold_type, "mode": mode, "reason_code": reason_code, "reason": reason.strip(), "requested_by": frappe.session.user, "dry_run": bool(int(dry_run or 0))}
	if ends_at:
		body["ends_at"] = ends_at
	if body["dry_run"]:
		body["client_reference"] = f"dry-run-{frappe.generate_hash(length=8)}"
		try:
			out = client(link.company).place_hold(link.service_id, body, key=f"dry-{frappe.generate_hash(length=12)}", requested_by=frappe.session.user)
		except api.NetavoError as e:
			frappe.throw(_("NETAVO would refuse it: {0}").format(e.code or e.status))
		return {"dry_run": True, "network_action": out.get("network_action"), "customer_message": out.get("customer_message"), "cap_remaining": out.get("cap_remaining")}
	hold = frappe.get_doc({"doctype": HOLD, "link": link.name, "unit": unit, "company": link.company, "service_id": link.service_id, "hold_type": hold_type, "mode": mode, "reason_code": reason_code,
	                       "reason": reason.strip(), "attachment": attachment or "", "ends_at": ends_at, "state": "Awaiting Approval" if hold_type == "terminate" else "Pending", "source": source, "requested_by": frappe.session.user})
	hold.insert(ignore_permissions=True)
	body["client_reference"] = hold.name  # the reference is ours, so a hold can always be found and released by it
	frappe.db.set_value(HOLD, hold.name, "problem", "", update_modified=False)
	if hold_type == "terminate":  # ending a customer's service is never one person's click: the request waits for the President's approval (Administrator for a sole President)
		return _ask_approval(hold, body)
	_send_place(hold, body)
	return {"hold": hold.name, "state": frappe.db.get_value(HOLD, hold.name, "state")}


def _ask_approval(hold, body: dict) -> dict:
	"""A termination is an Approval Request for the Estate President, with the attachment (the decision) on the hold. Nothing is sent to NETAVO until it is approved."""
	from estate_ops import approvals

	summary = f"End the internet service of {hold.unit} ({hold.reason_code}): {hold.reason[:200]}"
	name = approvals._create(approvals.TERMINATE, hold.company, hold, 0, summary, payload={"hold": hold.name, "body": body, "attachment": hold.attachment}, commit=False)
	frappe.db.set_value(HOLD, hold.name, "approval_request", name, update_modified=False)
	return {"hold": hold.name, "state": "Awaiting Approval", "pending": name, "message": _("Sent to the Estate President for approval. Nothing is sent to the internet provider until it is approved.")}


def apply_approved(req):
	"""Called by approvals.approve: the termination is sent now (this raises, and the request stays pending, if it cannot be placed)."""
	data = json.loads(req.payload or "{}")
	hold = frappe.get_doc(HOLD, data["hold"])
	if hold.state != "Awaiting Approval":
		frappe.throw(_("This termination is no longer waiting for approval."))
	why = paused_reason()
	if why:
		frappe.throw(why)
	body = {**data["body"], "approved_by": req.decided_by}
	frappe.db.set_value(HOLD, hold.name, "state", "Pending", update_modified=False)
	_send_place(hold, body)


def discard(req):
	"""A rejected request: the hold is closed, never sent."""
	data = json.loads(req.payload or "{}")
	if data.get("hold") and frappe.db.get_value(HOLD, data["hold"], "state") == "Awaiting Approval":
		frappe.db.set_value(HOLD, data["hold"], {"state": "Refused", "problem": f"The termination was rejected by {req.decided_by}: {(req.decision_reason or '')[:300]}"}, update_modified=False)


def _send_place(hold, body: dict):
	key = f"place-{hold.name}"
	try:
		out = client(hold.company).place_hold(hold.service_id, body, key=key, requested_by=body["requested_by"])
	except api.NetavoError as e:
		if e.retryable or e.code == "not_connected":
			_queue(hold, "place", body, key, str(e))
			return
		frappe.db.set_value(HOLD, hold.name, {"state": "Refused", "problem": f"{e.code or e.status}: {e.detail}"[:500]}, update_modified=False)
		frappe.throw(_("NETAVO refused the hold ({0}). Nothing was placed.").format(e.code or e.status))
	h = out["hold"]
	frappe.db.set_value(HOLD, hold.name, {"state": "Active", "hold_id": h["hold_id"], "network_state": h.get("network_state") or "", "placed_on": now_datetime()}, update_modified=False)
	_refresh_link(hold.link)


def _queue(hold, action: str, payload: dict, key: str, error: str):
	frappe.get_doc({"doctype": OUTBOX, "action": action, "hold": hold.name, "company": hold.company, "payload": json.dumps(payload, default=str), "idempotency_key": key, "state": "Pending",
	                "attempts": 1, "next_try": add_to_date(now_datetime(), minutes=5), "last_error": error[:500]}).insert(ignore_permissions=True)


@frappe.whitelist(methods=["POST"])
def release_hold(name: str, note: str) -> str:
	"""Release ESTAVO's own hold, with a reason. Allowed whatever the pause, by whoever may place holds."""
	_manage()
	hold = frappe.get_doc(HOLD, name)
	if hold.state not in ("Pending", "Active"):
		frappe.throw(_("This hold is not active."))
	if hold.not_ours_since:
		frappe.throw(_("NETAVO's staff have taken over this hold: it is theirs now, and ESTAVO does not release it."))
	if len((note or "").strip()) < 3:
		frappe.throw(_("Give a reason for releasing it."))
	return _release(hold, note.strip(), frappe.session.user)


def _release(hold, note: str, by: str) -> str:
	body = {"reason": note, "requested_by": by}
	key = f"release-{hold.name}"
	try:
		c = client(hold.company)
		if hold.hold_id:
			c.release_hold(hold.hold_id, body, key, by)
		else:  # never confirmed: NETAVO may or may not have it; the reference is ours
			c.release_by_reference(hold.name, body, key, by)
	except api.NetavoError as e:
		if e.code in ("hold_not_found", "not_found") or e.status == 404:
			pass  # nothing to release on their side
		elif e.retryable or e.code == "not_connected":
			frappe.db.set_value(HOLD, hold.name, {"released_by": by, "release_note": note}, update_modified=False)
			_queue(hold, "release", body, key, str(e))
			return "queued"
		else:
			frappe.throw(_("NETAVO refused the release ({0}).").format(e.code or e.status))
	frappe.db.set_value(HOLD, hold.name, {"state": "Released", "released_by": by, "released_on": now_datetime(), "release_note": note}, update_modified=False)
	_refresh_link(hold.link)
	return "released"


def _refresh_link(link_name: str):
	try:
		link = frappe.get_doc(LINK, link_name)
		_apply_status(link, client(link.company).service(link.service_id))
	except Exception:
		pass  # the hold itself is recorded; the next daily refresh catches the status up


# -- the daily job ------------------------------------------------------------------------------------------------------------------------------
def daily(company: str | None = None) -> dict:
	"""Outbox retries, reconciliation of active holds, status refresh, and wind-down for an estate whose service is off. Tells residents what NETAVO has confirmed and they have not yet been told (held while notifications are off)."""
	out = {"retried": 0, "gave_up": 0, "reconciled": 0, "refreshed": 0, "wound_down": 0}
	for name in frappe.get_all(OUTBOX, filters={"state": "Pending", "next_try": ["<=", now_datetime()], **({"company": company} if company else {})}, pluck="name"):
		item = frappe.get_doc(OUTBOX, name)
		hold = frappe.get_doc(HOLD, item.hold)
		try:
			if item.action == "place":
				out_ = client(item.company).place_hold(hold.service_id, json.loads(item.payload), item.idempotency_key, json.loads(item.payload).get("requested_by", ""))
				h = out_["hold"]
				frappe.db.set_value(HOLD, hold.name, {"state": "Active", "hold_id": h["hold_id"], "network_state": h.get("network_state") or "", "placed_on": now_datetime()}, update_modified=False)
			else:
				body = json.loads(item.payload)
				c = client(item.company)
				c.release_hold(hold.hold_id, body, item.idempotency_key, body["requested_by"]) if hold.hold_id else c.release_by_reference(hold.name, body, item.idempotency_key, body["requested_by"])
				frappe.db.set_value(HOLD, hold.name, {"state": "Released", "released_on": now_datetime()}, update_modified=False)
			frappe.db.set_value(OUTBOX, name, {"state": "Sent"}, update_modified=False)
			out["retried"] += 1
		except api.NetavoError as e:
			tries = int(item.attempts or 0) + 1
			if not (e.retryable or e.code == "not_connected") or tries >= MAX_TRIES:
				frappe.db.set_value(OUTBOX, name, {"state": "Gave up", "attempts": tries, "last_error": str(e)[:500]}, update_modified=False)
				frappe.db.set_value(HOLD, hold.name, {"state": "Failed" if item.action == "place" else hold.state, "problem": str(e)[:500]}, update_modified=False)
				out["gave_up"] += 1
			else:
				frappe.db.set_value(OUTBOX, name, {"attempts": tries, "next_try": add_to_date(now_datetime(), minutes=min(5 * 2 ** tries, 720)), "last_error": str(e)[:500]}, update_modified=False)
	for co in ([company] if company else frappe.get_all("Company", pluck="name")):
		if not enabled(co):
			for name in frappe.get_all(HOLD, filters={"company": co, "state": ["in", ("Pending", "Active")]}, pluck="name"):
				_release(frappe.get_doc(HOLD, name), "ESTAVO's internet service was switched off for this estate: every hold is released", "system")
				out["wound_down"] += 1
			continue
		if not api.connection() and not frappe.flags.in_test:
			continue
		for name in frappe.get_all(LINK, filters={"company": co, "active": 1}, pluck="name"):
			link = frappe.get_doc(LINK, name)
			try:
				c = client(co)
				_apply_status(link, c.service(link.service_id))
				out["refreshed"] += 1
				remote = {h["hold_id"]: h for h in (c.holds_of(link.service_id).get("data") or [])} if frappe.db.exists(HOLD, {"link": name, "state": "Active"}) else {}
				for hn in frappe.get_all(HOLD, filters={"link": name, "state": "Active"}, fields=["name", "hold_id"]):
					h = remote.get(hn.hold_id)
					if h and h.get("state") != "active":
						frappe.db.set_value(HOLD, hn.name, {"state": "Released", "released_on": now_datetime(), "release_note": f"released on NETAVO's side ({h.get('release_trigger') or h.get('state')})", "network_state": h.get("network_state") or ""}, update_modified=False)
						out["reconciled"] += 1
					elif h:
						frappe.db.set_value(HOLD, hn.name, "network_state", h.get("network_state") or "", update_modified=False)
			except api.NetavoError:
				continue
	out["told"] = notices.send_pending(company)
	return out


@frappe.whitelist()
def unit_panel(unit: str) -> dict:
	"""What the unit form shows: nothing when the service is off for the estate; otherwise the link, the status and the holds (as last seen; `refresh` asks NETAVO)."""
	company = frappe.db.get_value("Unit", unit, "company")
	if not enabled(company) or not (set(frappe.get_roles()) & set(MANAGE + (roles.OFFICE, "System Manager"))):
		return {"enabled": False}
	return {"enabled": True, "connected": bool(api.connection()) or bool(frappe.flags.in_test), "paused": paused_reason(), "can_terminate": roles.PRESIDENT in roles.roles_of(), **panel(unit)}
