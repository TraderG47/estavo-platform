import json

import frappe

from estate_ops.access import checkin_notice, guard_keys
from estate_ops.utils import system_user
from estate_ops.whatsapp import commands, delivery, optin, verification
from estate_ops.whatsapp.contacts import resolve_active_occupant_row, resolve_owner
from estate_ops.whatsapp.security import verify_webhook_signature


@frappe.whitelist(allow_guest=True, methods=["GET", "POST"])
def meta_webhook():
	if frappe.request.method == "GET":
		return _handle_verification()
	return _handle_incoming()


def _handle_verification():
	mode = frappe.form_dict.get("hub.mode")
	token = frappe.form_dict.get("hub.verify_token")
	challenge = frappe.form_dict.get("hub.challenge")

	expected_token = frappe.conf.get("whatsapp_verify_token")
	if mode == "subscribe" and expected_token and token == expected_token:
		frappe.response["type"] = "txt"
		frappe.response["doctype"] = "estate_ops_webhook_verify"
		frappe.response["result"] = challenge
		return

	frappe.throw("Webhook verification failed", frappe.PermissionError)


def _handle_incoming():
	raw_body = frappe.request.get_data(cache=True)
	signature = frappe.request.headers.get("X-Hub-Signature-256", "")
	if not verify_webhook_signature(raw_body, signature):
		frappe.throw("Invalid signature", frappe.PermissionError)

	payload = json.loads(raw_body)
	from estate_ops.whatsapp import channel

	if not channel.enabled():
		return "OK"  # an email-only site has no number: nothing to receive
	mine, waba = channel.own_number(), channel.own_waba()
	for entry in payload.get("entry", []):
		for change in entry.get("changes", []):
			value = change.get("value", {})
			number = str((value.get("metadata") or {}).get("phone_number_id") or "")
			if not number:  # a WABA-level event: on the estate's own WABA, refresh template statuses
				if (change.get("field") == "message_template_status_update" and waba and str(entry.get("id")) == waba
						and not channel.shared_waba()):
					frappe.enqueue("estate_ops.whatsapp.template_api.sync_statuses", queue="short", job_id="wa-template-sync", deduplicate=True)
				continue
			if mine and number != mine:  # estavo-hooks sends a POST to every estate it concerns: skip the others' changes
				frappe.logger("whatsapp").info(f"skipped a change for number {number}: not this estate's")
				continue
			# Delivery statuses of messages we sent: record them, never treat them as inbound (no reply).
			statuses = value.get("statuses", []) or []
			for event in statuses:
				try:
					delivery.handle_status_event(event)  # stored raw (matched or not), then applied to its row and, for a check-in notice, to its status
				except Exception:
					frappe.db.rollback()
					frappe.log_error(title="Delivery status not recorded", message=str(event.get("id")))
			if statuses:
				frappe.db.commit()
			for message in value.get("messages", []):
				if inbound_text(message) is None:
					continue
				log_name = _record_inbound(message)
				if log_name:
					frappe.enqueue(
						"estate_ops.whatsapp.webhook.process_message",
						queue="short",
						log_name=log_name,
					)
	return "OK"


# What a tapped quick-reply button means, exactly as if the person had typed it.
BUTTON_TEXT = {"yes, it's me": "YES", "yes": "YES", "no": "NO", "confirm": "HI"}
BUTTON_PAYLOADS = {"YES", "NO", "HI"}


def inbound_text(message: dict):
	"""The text to process for an inbound message: typed text as-is; a tapped template
	quick-reply (type "button") or interactive button reply mapped to YES / NO / HI.
	None for anything else (images, unknown buttons...)."""
	kind = message.get("type")
	if kind == "text":
		return message.get("text", {}).get("body", "")
	if kind == "button":
		button = message.get("button", {})
		payload = (button.get("payload") or "").strip().upper()
		if payload in BUTTON_PAYLOADS:
			return payload
		return BUTTON_TEXT.get((button.get("text") or "").strip().lower())
	if kind == "interactive":
		reply = message.get("interactive", {}).get("button_reply", {})
		payload = (reply.get("id") or "").strip().upper()
		if payload in BUTTON_PAYLOADS:
			return payload
		return BUTTON_TEXT.get((reply.get("title") or "").strip().lower())
	return None


def _record_inbound(message: dict):
	"""Creates the log row immediately, using message_id's unique
	constraint for idempotency. Returns None (and does nothing else) for a
	message we've already seen — Meta's webhook can redeliver the same
	message, and this is what stops it being processed twice."""
	try:
		log = frappe.get_doc(
			{
				"doctype": "WhatsApp Message Log",
				"message_id": message["id"],
				"phone_number": message["from"],
				"message_body": inbound_text(message) or "",
			}
		)
		log.insert(ignore_permissions=True)
		frappe.db.commit()
		return log.name
	except frappe.DuplicateEntryError:
		frappe.db.rollback()
		return None


def _keep(log, guard: str):
	"""Issuing a key commits: read the log row again before writing to it."""
	log.reload()
	log.gate_guard = guard
	return log


def process_message(log_name: str):
	with system_user.acting_as(system_user.WHATSAPP):
		_process_message(log_name)


def _process_message(log_name: str):
	log = frappe.get_doc("WhatsApp Message Log", log_name)
	guard = guard_keys.guard_for_sender(log.phone_number)  # before any resident or landlord lookup: never both
	if not guard:
		optin.record_inbound(log.phone_number)
	row = None if guard else resolve_active_occupant_row(log.phone_number)
	owner = None if guard or row else resolve_owner(log.phone_number)

	if guard:
		contact, registered = None, 1
		log.gate_guard = guard
		matched_command, reply_parts = guard_keys.handle_message(guard, log.message_body)
		log = _keep(log, guard)
	elif owner and not optin.is_opted_in(owner.contact):
		# An owner on record who has not confirmed yet: the prompt, before anything else.
		contact, registered, matched_command = owner.contact, 0, "VERIFY"
		reply_parts = verification.handle_unconfirmed_owner(owner, log.message_body)
	elif owner:
		# A non-resident owner: owner-billed account commands and REPORT only (commands.dispatch).
		contact, registered = owner.contact, 1
		matched_command, reply_parts = commands.dispatch(owner.contact, owner.customer, log.message_body)
	elif not row:
		# No currently-active occupancy at all — unknown number, a Former
		# Resident, or a former occupant whose phone got recycled. Flat
		# refusal, nothing else revealed.
		contact, registered, matched_command = None, 0, None
		reply_parts = [commands.UNREGISTERED_REPLY]
	elif not row.whatsapp_verified or not optin.is_opted_in(row.contact):
		# Active, but hasn't confirmed by YES from this number yet — self-verification
		# flow (whatsapp/verification.py), never normal command dispatch.
		contact, registered, matched_command = row.contact, 0, "VERIFY"
		reply_parts = verification.handle_unverified_message(row, log.message_body)
	else:
		contact, registered = row.contact, 1
		matched_command, reply_parts = commands.dispatch(row.contact, row.customer, log.message_body)

	sent = []
	reply_ids = commands.send_reply(log.phone_number, reply_parts, sent)
	log.message_type = next((kind for kind in ("Image", "Document", "Buttons", "Text") if kind in {s[0] for s in sent}), "")

	log.contact = contact
	log.registered = registered
	log.matched_command = matched_command
	log.reply_message_ids = ", ".join(i for i in (reply_ids or []) if i) or None  # the wamids Meta gave our reply, to match its delivery status
	log.reply_body = "\n---\n".join(text for _, text in sent)
	log.save(ignore_permissions=True)
	frappe.db.commit()
