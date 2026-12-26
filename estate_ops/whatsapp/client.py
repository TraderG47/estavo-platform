import mimetypes
import os
import tempfile

import frappe
import requests

GRAPH_API_VERSION = "v21.0"


def _config():
	from estate_ops.whatsapp import channel

	channel.require()
	access_token = frappe.conf.get("whatsapp_access_token")
	phone_number_id = frappe.conf.get("whatsapp_phone_number_id")
	if not access_token or not phone_number_id:
		frappe.throw(
			"whatsapp_access_token / whatsapp_phone_number_id not set in site_config.json"
		)
	return access_token, phone_number_id


def _guard(to: str, reply: bool):
	"""Every send passes here. Only a reply to the number's own message goes to a number that
	has not opted in (whatsapp/optin.py). Nothing at all is sent while the ESTAVO licence is on hold."""
	from estate_ops.licensing import enforce
	from estate_ops.whatsapp import channel

	channel.require()  # email-only site: never sent, by any path
	if enforce.notices_stopped():
		raise enforce.ServiceOnHold(enforce.NOTICES_STOPPED_REASON)
	if reply:
		return
	from estate_ops.whatsapp import optin

	if not optin.may_send(to):
		raise optin.NotOptedIn(optin.NOT_OPTED_IN)


def send_text_message(to: str, body: str, *, reply: bool = False):
	_guard(to, reply)
	access_token, phone_number_id = _config()
	url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{phone_number_id}/messages"
	response = requests.post(
		url,
		json={
			"messaging_product": "whatsapp",
			"to": to,
			"type": "text",
			"text": {"body": body},
		},
		headers={"Authorization": f"Bearer {access_token}"},
		timeout=15,
	)
	response.raise_for_status()
	return response.json()


def send_interactive_buttons(to: str, body: str, buttons: list, footer: str = None, *, reply: bool = False):
	"""A free-form message with reply buttons (only inside the 24-hour window). Each button is
	`id` = `title` (e.g. YES, NO): a tap comes back to the webhook as an interactive button reply."""
	_guard(to, reply)
	access_token, phone_number_id = _config()
	url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{phone_number_id}/messages"
	interactive = {
		"type": "button", "body": {"text": body},
		"action": {"buttons": [{"type": "reply", "reply": {"id": str(b), "title": str(b)}} for b in buttons]},
	}
	if footer:
		interactive["footer"] = {"text": footer}
	response = requests.post(
		url, json={"messaging_product": "whatsapp", "to": to, "type": "interactive", "interactive": interactive},
		headers={"Authorization": f"Bearer {access_token}"}, timeout=15,
	)
	response.raise_for_status()
	return response.json()


def send_link_message(to: str, body: str, label: str, link: str, *, reply: bool = False):
	"""A free-form message with one link button (only inside the 24-hour window)."""
	_guard(to, reply)
	access_token, phone_number_id = _config()
	response = requests.post(
		f"https://graph.facebook.com/{GRAPH_API_VERSION}/{phone_number_id}/messages",
		json={"messaging_product": "whatsapp", "to": to, "type": "interactive",
			"interactive": {"type": "cta_url", "body": {"text": body}, "action": {"name": "cta_url", "parameters": {"display_text": label, "url": link}}}},
		headers={"Authorization": f"Bearer {access_token}"}, timeout=15,
	)
	response.raise_for_status()
	return response.json()


def send_template_message(to: str, template: str, body_params: list, language: str = "en", button_params: list = None, quick_replies: list = None):
	"""An approved message template (needed to start a conversation outside the
	24h window). `body_params` fill the template's {{1}}, {{2}}... text variables.
	`button_params` (optional) are the dynamic suffixes of its URL buttons, in
	button order; a static URL button needs none. `quick_replies` are the payloads
	of quick-reply buttons, in button order (the tap comes back to the webhook
	carrying that payload)."""
	_guard(to, False)
	access_token, phone_number_id = _config()
	url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{phone_number_id}/messages"
	components = []
	if body_params:
		components.append({"type": "body", "parameters": [{"type": "text", "text": str(p)} for p in body_params]})
	for index, suffix in enumerate(button_params or []):
		components.append(
			{
				"type": "button",
				"sub_type": "url",
				"index": str(index),
				"parameters": [{"type": "text", "text": str(suffix)}],
			}
		)
	for index, payload in enumerate(quick_replies or []):
		components.append(
			{
				"type": "button",
				"sub_type": "quick_reply",
				"index": str(index),
				"parameters": [{"type": "payload", "payload": str(payload)}],
			}
		)
	response = requests.post(
		url,
		json={
			"messaging_product": "whatsapp",
			"to": to,
			"type": "template",
			"template": {"name": template, "language": {"code": language}, "components": components},
		},
		headers={"Authorization": f"Bearer {access_token}"},
		timeout=15,
	)
	response.raise_for_status()
	return response.json()


def upload_media(file_path: str, filename: str) -> str:
	access_token, phone_number_id = _config()
	url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{phone_number_id}/media"
	mime_type = mimetypes.guess_type(filename)[0] or "application/pdf"
	with open(file_path, "rb") as f:
		response = requests.post(
			url,
			headers={"Authorization": f"Bearer {access_token}"},
			data={"messaging_product": "whatsapp"},
			files={"file": (filename, f, mime_type)},
			timeout=30,
		)
	response.raise_for_status()
	return response.json()["id"]


def upload_image(png: bytes, filename: str = "code.png") -> str:
	"""Upload a picture from memory: it is never written to disk here or given a public address."""
	access_token, phone_number_id = _config()
	response = requests.post(
		f"https://graph.facebook.com/{GRAPH_API_VERSION}/{phone_number_id}/media",
		headers={"Authorization": f"Bearer {access_token}"},
		data={"messaging_product": "whatsapp"},
		files={"file": (filename, png, "image/png")},
		timeout=30,
	)
	response.raise_for_status()
	return response.json()["id"]


def send_image(to: str, png: bytes, caption: str, *, reply: bool = False):
	_guard(to, reply)  # before the upload
	media_id = upload_image(png)
	access_token, phone_number_id = _config()
	response = requests.post(
		f"https://graph.facebook.com/{GRAPH_API_VERSION}/{phone_number_id}/messages",
		json={"messaging_product": "whatsapp", "to": to, "type": "image", "image": {"id": media_id, "caption": caption}},
		headers={"Authorization": f"Bearer {access_token}"},
		timeout=15,
	)
	response.raise_for_status()
	return response.json()


def send_document_message(to: str, media_id: str, filename: str, caption: str = None, *, reply: bool = False):
	_guard(to, reply)
	access_token, phone_number_id = _config()
	url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{phone_number_id}/messages"
	document = {"id": media_id, "filename": filename}
	if caption:
		document["caption"] = caption
	response = requests.post(
		url,
		json={
			"messaging_product": "whatsapp",
			"to": to,
			"type": "document",
			"document": document,
		},
		headers={"Authorization": f"Bearer {access_token}"},
		timeout=15,
	)
	response.raise_for_status()
	return response.json()


def send_pdf(to: str, pdf_bytes: bytes, filename: str, caption: str = None, *, reply: bool = False):
	"""Writes pdf_bytes to a temp file, uploads it, sends it as a document."""
	_guard(to, reply)  # before the upload
	with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
		f.write(pdf_bytes)
		tmp_path = f.name
	try:
		media_id = upload_media(tmp_path, filename)
		return send_document_message(to, media_id, filename, caption=caption, reply=reply)
	finally:
		os.unlink(tmp_path)
