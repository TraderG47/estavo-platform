"""WhatsApp delivery records.

Meta accepts a message first and tells us what happened to it afterwards, in `statuses` webhooks (sent, delivered, read, failed, with an
error code and title when it failed). A "Sent" in our log only means Meta accepted it. So:

* every outbound send stores its message id (wamid) on its row: Estate Notification Log.message_id, or WhatsApp Message Log
  .reply_message_ids for a reply to a resident's message;
* every status webhook is stored raw as a WhatsApp Status Event, matched or not (an event for a message we have no row for is never
  discarded). Raw events are kept 90 days;
* a matched event also updates its row: the delivery status (never backwards) and, for a failure, the error code, title and details;
* failed sends go to the System Managers in a digest (hourly, only when there is something new), with the error title and, for the
  common codes, what it means, so a payment or eligibility problem (131042) is seen the same day."""

import json

import frappe
from frappe.utils import add_to_date, escape_html, now_datetime

RETENTION_DAYS = 90
# What the common Meta error codes mean, in plain words (Meta's own title is always shown too).
MEANINGS = {
	"131042": "business eligibility or payment problem: check the WhatsApp Business account's payment method in Meta Business Suite",
	"131026": "the message could not be delivered: the number may not be on WhatsApp, or the person cannot receive it",
	"131047": "the 24-hour reply window had closed: a template is needed to start a conversation",
	"131049": "Meta chose not to deliver this (healthy-ecosystem limit); retrying later may work",
	"131050": "the person has opted out of messages from businesses",
	"131056": "too many messages to this number in a short time",
	"131048": "spam rate limit: Meta has restricted sending",
	"132000": "the number of template parameters sent does not match the template",
	"132001": "the template does not exist or is not approved in this language",
	"132015": "the template is paused (low quality)",
	"132016": "the template is disabled",
	"130429": "rate limit reached on the sending number",
	"190": "the access token has expired or been revoked",
	"100": "Meta rejected the request as invalid",
}


def message_id_of(response) -> str | None:
	"""The wamid from a Graph API send response ({"messages": [{"id": "wamid..."}]}); None for anything else."""
	if not isinstance(response, dict):
		return None
	messages = response.get("messages")
	first = messages[0] if isinstance(messages, list) and messages else None
	value = first.get("id") if isinstance(first, dict) else None
	return value if isinstance(value, str) and value else None


def _error_fields(event: dict) -> dict:
	errors = event.get("errors") or []
	first = errors[0] if errors and isinstance(errors[0], dict) else {}
	data = first.get("error_data") if isinstance(first.get("error_data"), dict) else {}
	return {
		"error_code": str(first.get("code") or "") or None, "error_title": str(first.get("title") or "")[:140] or None,
		"error_message": str(first.get("message") or "")[:500] or None,
		"error_details": str(data.get("details") or first.get("details") or "")[:500] or None,
	}


def _event_time(event: dict):
	try:
		from datetime import datetime

		from frappe.utils import convert_utc_to_system_timezone

		return convert_utc_to_system_timezone(datetime.utcfromtimestamp(int(event["timestamp"]))).replace(tzinfo=None)
	except Exception:
		return None


def handle_status_event(event: dict):
	"""One entry of `statuses` from the webhook. Never replies to anyone. Stores the event raw first; then updates the row it belongs to."""
	if not isinstance(event, dict):
		return None
	status = str(event.get("status") or "").strip().lower()
	message_id = str(event.get("id") or "") or None
	errors = _error_fields(event) if status == "failed" or event.get("errors") else {}
	notification = frappe.db.get_value("Estate Notification Log", {"message_id": message_id}, "name") if message_id else None
	reply = frappe.db.get_value("WhatsApp Message Log", {"reply_message_ids": ["like", f"%{message_id}%"]}, "name") if message_id and not notification else None
	row = frappe.get_doc(
		{
			"doctype": "WhatsApp Status Event", "message_id": message_id, "status": status, "event_time": _event_time(event), "received_on": now_datetime(),
			"recipient_id": str(event.get("recipient_id") or "") or None, **errors, "matched": 1 if (notification or reply) else 0,
			"notification_log": notification, "message_log": reply, "raw_event": json.dumps(event, ensure_ascii=False, default=str),
		}
	).insert(ignore_permissions=True)
	if notification:
		_apply_to_notification(notification, event, status, errors)
	if reply:
		_apply_to_reply(reply, message_id, status, errors)
	return row.name


def _apply_to_notification(name: str, event: dict, status: str, errors: dict) -> None:
	from estate_ops.access import checkin_notice

	detail = " ".join(x for x in (errors.get("error_title"), errors.get("error_message")) if x) or None
	checkin_notice.apply_delivery_status(event.get("id"), status, detail)  # rank rules, and the check-in notice's own status
	values = {"delivery_updated_on": now_datetime()}
	if status == "failed":
		values.update(
			delivery_error_code=errors.get("error_code"), delivery_error_title=errors.get("error_title"),
			delivery_error_detail=" | ".join(x for x in (errors.get("error_message"), errors.get("error_details")) if x) or None, delivery_status="Failed",
		)
	elif status in ("sent", "delivered", "read"):
		pass  # apply_delivery_status has set the status (and never moves it backwards)
	frappe.db.set_value("Estate Notification Log", name, values, update_modified=False)


def _apply_to_reply(name: str, message_id: str, status: str, errors: dict) -> None:
	line = f"{message_id}: {status}" + (f" ({errors.get('error_code')} {errors.get('error_title')})" if errors.get("error_code") else "")
	current = frappe.db.get_value("WhatsApp Message Log", name, "reply_delivery") or ""
	frappe.db.set_value("WhatsApp Message Log", name, "reply_delivery", (current + "\n" + line).strip()[-1000:], update_modified=False)


# -- the failure digest -----------------------------------------------------------------------------------------

def _mask(number) -> str:
	digits = "".join(ch for ch in str(number or "") if ch.isdigit())
	return ("…" + digits[-4:]) if digits else "(no number)"


def send_failure_digest():
	"""Hourly: one email to the System Managers listing failed WhatsApp sends not yet reported (a failure Meta reported afterwards, and a
	send that failed on our side). Nothing new, nothing sent. A staff alert, so it goes out whatever the notifications switch says."""
	since = add_to_date(now_datetime(), days=-7)
	items, event_ids, log_ids = [], [], set()
	for ev in frappe.get_all(
		"WhatsApp Status Event", filters={"status": "failed", "failure_reported_on": ["is", "not set"], "creation": [">", since]},
		fields=["name", "message_id", "error_code", "error_title", "error_message", "error_details", "recipient_id", "notification_log", "message_log", "received_on"], order_by="creation",
	):
		event_ids.append(ev.name)
		what = frappe.db.get_value("Estate Notification Log", ev.notification_log, ["template_key", "reference_name"], as_dict=True) if ev.notification_log else None
		if ev.notification_log:
			log_ids.add(ev.notification_log)
		items.append({"when": ev.received_on, "what": (what.template_key if what else "reply or unmatched message"), "ref": (what.reference_name if what else ev.message_id), "to": _mask(ev.recipient_id),
			"code": ev.error_code, "title": ev.error_title, "detail": " | ".join(x for x in (ev.error_message, ev.error_details) if x)})
	for row in frappe.get_all(
		"Estate Notification Log", filters={"channel": "WhatsApp", "status": "Failed", "failure_reported_on": ["is", "not set"], "creation": [">", since]},
		fields=["name", "template_key", "reference_name", "contact", "detail", "delivery_error_code", "delivery_error_title", "delivery_error_detail", "creation"], order_by="creation",
	):
		if row.name in log_ids:
			log_ids.add(row.name)
			continue  # already listed through its status event
		log_ids.add(row.name)
		mobile = frappe.db.get_value("Contact", row.contact, "mobile_no") if row.contact else None
		items.append({"when": row.creation, "what": row.template_key, "ref": row.reference_name, "to": _mask(mobile), "code": row.delivery_error_code,
			"title": row.delivery_error_title or "could not be sent (see the Error Log)", "detail": row.delivery_error_detail or row.detail or ""})
	if not items:
		return 0
	rows = ""
	for i in items:
		meaning = MEANINGS.get(str(i["code"] or ""), "")
		rows += (
			f"<tr><td>{escape_html(str(i['when'])[:16])}</td><td>{escape_html(str(i['what'] or ''))}</td><td>{escape_html(str(i['ref'] or ''))}</td><td>{escape_html(i['to'])}</td>"
			f"<td><b>{escape_html(str(i['code'] or '-'))}</b> {escape_html(str(i['title'] or ''))}<br>{escape_html(i['detail'] or '')}"
			+ (f"<br><i>{escape_html(meaning)}</i>" if meaning else "") + "</td></tr>"
		)
	first = next((i for i in items if i["title"]), items[0])
	body = (
		f"<p>{len(items)} WhatsApp message(s) failed. Meta accepted them but could not deliver them, or we could not send them.</p>"
		f"<table border='1' cellpadding='4' cellspacing='0'><tr><th>When</th><th>Message</th><th>For</th><th>To</th><th>Error</th></tr>{rows}</table>"
		"<p>Each is also on its Estate Notification Log row and in WhatsApp Status Event. Raw events are kept 90 days.</p>"
	)
	from estate_ops.payments import gateway

	gateway.email_system_managers(None, f"WhatsApp: {len(items)} failed, {first['code'] or ''} {first['title'] or ''}".strip(), body)
	now = now_datetime()
	for name in event_ids:
		frappe.db.set_value("WhatsApp Status Event", name, "failure_reported_on", now, update_modified=False)
	for name in log_ids:
		frappe.db.set_value("Estate Notification Log", name, "failure_reported_on", now, update_modified=False)
	frappe.db.commit()
	return len(items)


def purge_old_events():
	"""Raw status events (matched or not) are kept 90 days. What they did to their rows stays on the rows."""
	frappe.db.delete("WhatsApp Status Event", {"creation": ["<", add_to_date(now_datetime(), days=-RETENTION_DAYS)]})
