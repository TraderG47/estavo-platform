import json

import frappe

from estate_ops.whatsapp import commands
from estate_ops.whatsapp.contacts import find_contact_by_phone, get_linked_customer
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
	for entry in payload.get("entry", []):
		for change in entry.get("changes", []):
			value = change.get("value", {})
			for message in value.get("messages", []):
				if message.get("type") != "text":
					continue
				wa_id = message["from"]
				body = message.get("text", {}).get("body", "")
				frappe.enqueue(
					"estate_ops.whatsapp.webhook.process_message",
					queue="short",
					wa_id=wa_id,
					body=body,
				)
	return "OK"


def process_message(wa_id: str, body: str):
	contact = find_contact_by_phone(wa_id)
	customer = get_linked_customer(contact) if contact else None

	if not contact or not customer:
		reply_parts = [commands.UNREGISTERED_REPLY]
		matched_command = None
	else:
		matched_command, reply_parts = commands.dispatch(contact, customer, body)

	commands.send_reply(wa_id, reply_parts)

	frappe.get_doc(
		{
			"doctype": "WhatsApp Message Log",
			"phone_number": wa_id,
			"contact": contact,
			"registered": 1 if (contact and customer) else 0,
			"message_body": body,
			"matched_command": matched_command,
			"reply_body": "\n---\n".join(
				part if isinstance(part, str) else f"[PDF: {part[2]}]"
				for part in reply_parts
			),
		}
	).insert(ignore_permissions=True)
	frappe.db.commit()
