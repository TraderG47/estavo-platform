"""Is WhatsApp on for this site (spec 5)? A tenant without an assigned number is email-only: nothing is sent by
WhatsApp, every notice goes by email, and there is no fallback to another number.

Provisioning writes site config `estavo_whatsapp` (1 with a number in the registry, 0 without) together with the
number's `whatsapp_phone_number_id`, `whatsapp_business_account_id` and `whatsapp_waba` (flexsource / estate). A site
with no `estavo_whatsapp` at all (a development or test site) keeps the earlier behaviour: on when configured."""

import frappe

EMAIL_ONLY = "WhatsApp is off on this site (no number assigned): email only"


class WhatsAppOff(frappe.ValidationError):
	pass


def enabled() -> bool:
	flag = frappe.conf.get("estavo_whatsapp")
	if flag is not None and not int(flag):
		return False
	return True


def require():
	if not enabled():
		raise WhatsAppOff(EMAIL_ONLY)


def own_number() -> str:
	return str(frappe.conf.get("whatsapp_phone_number_id") or "")


def own_waba() -> str:
	return str(frappe.conf.get("whatsapp_business_account_id") or "")


def shared_waba() -> bool:
	"""On Flexsource's WABA the estavo_* templates are a pool shared by every estate on it, managed at platform level."""
	return frappe.conf.get("whatsapp_waba") == "flexsource"


def install_credentials():
	"""bench execute (from ops/tenant.py whatsapp): copy this site's WhatsApp credentials from the file the ops host
	wrote (/run/estavo-secrets/<site>.whatsapp.json, mounted read-only) into site_config. Never printed."""
	import json
	import os

	from frappe.installer import update_site_config

	path = f"/run/estavo-secrets/{frappe.local.site}.whatsapp.json"
	if not os.path.exists(path):
		frappe.throw(f"no WhatsApp credential file for {frappe.local.site}")
	with open(path) as f:
		values = json.load(f)
	for key, conf_key in (("access_token", "whatsapp_access_token"), ("verify_token", "whatsapp_verify_token"),
			("app_secret", "whatsapp_app_secret")):
		if not values.get(key):
			frappe.throw(f"the credential file has no {key}")
		update_site_config(conf_key, values[key])
	print("WhatsApp credentials installed")
