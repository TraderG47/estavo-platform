"""Who the estate is, from its own site (spec section 7).

The release is generic: nothing in the code names an estate. Every name, link, address and colour a person sees is
read here, per request, from the site's Estate Settings and the site's own URL. A new tenant gets a neutral ESTAVO
default that shows its own name (the Company name).
"""

import json

import frappe
from frappe.utils import get_url

PRODUCT = "ESTAVO"
DEFAULT_COLOUR = "#0e1b2c"
SERVICE_DOMAIN = "estavo.example"  # the platform's own service users; never a mailbox

FIELDS = ("estate_display_name", "brand_color", "estate_logo", "estate_favicon", "portal_title", "login_text",
	"email_sender_name", "email_footer", "meta_description", "office_email", "whatsapp_display_number")


def estate_company(company: str | None = None) -> str | None:
	"""The estate this site serves: the company given, the site's default company, or its only Estate Settings."""
	if company:
		return company
	default = frappe.db.get_single_value("Global Defaults", "default_company") if frappe.db else None
	if default and frappe.db.exists("Estate Settings", default):
		return default
	names = frappe.get_all("Estate Settings", pluck="name", limit=2, order_by="creation asc")
	return names[0] if names else default


def settings(company: str | None = None) -> frappe._dict:
	"""The branding values, with the neutral defaults filled in (read each time: one small query)."""
	company = estate_company(company)
	row = frappe._dict()
	if company and frappe.db.exists("Estate Settings", company):
		meta = frappe.get_meta("Estate Settings")
		present = [f for f in FIELDS if meta.has_field(f)]
		row = frappe._dict(frappe.db.get_value("Estate Settings", company, present, as_dict=True) or {})
	name = row.get("estate_display_name") or company or PRODUCT
	out = frappe._dict(
		company=company,
		estate_name=name,
		colour=row.get("brand_color") or DEFAULT_COLOUR,
		logo=row.get("estate_logo") or "",
		favicon=row.get("estate_favicon") or "",
		portal_title=row.get("portal_title") or name,
		login_text=row.get("login_text") or f"Sign in to {name}",
		sender_name=row.get("email_sender_name") or name,
		email_footer=row.get("email_footer") or name,
		meta_description=row.get("meta_description") or f"{name}: residents' portal",
		office_email=row.get("office_email") or "",
		whatsapp_number=row.get("whatsapp_display_number") or "",
	)
	return out


def estate_name(company: str | None = None) -> str:
	return settings(company).estate_name


def portal_url(path: str = "") -> str:
	"""A link on this site, built from the site's own URL (host_name), never a hard-coded domain."""
	return get_url(path)


def office_email(company: str | None = None) -> str:
	"""Where people are told to write: the estate's office email, else its payments email, else nothing."""
	s = settings(company)
	if s.office_email:
		return s.office_email
	if s.company and frappe.db.exists("Estate Settings", s.company):
		return frappe.db.get_value("Estate Settings", s.company, "payments_fallback_email") or ""
	return ""


def service_user(local: str) -> str:
	"""A platform service user's address, e.g. payment.gateway@estavo.example: the same on every site, never mailed."""
	return f"{local}@{SERVICE_DOMAIN}"


MANIFESTS = {
	"portal": {"suffix": "", "start_url": "/my-estate"},
	"gate": {"suffix": " Gate", "start_url": "/gate"},
}


@frappe.whitelist(allow_guest=True, methods=["GET"])
def manifest(app: str = "portal"):
	"""The web app manifest, per site: the estate's own name and colour (the shared /assets carry no tenant)."""
	spec = MANIFESTS.get(app) or MANIFESTS["portal"]
	s = settings()
	icons = [
		{"src": f"/assets/estate_ops/estate_ops/{name}", "sizes": size, "type": "image/png", "purpose": purpose}
		for name, size, purpose in (("icon-192.png", "192x192", "any"), ("icon-512.png", "512x512", "any"),
			("icon-maskable-192.png", "192x192", "maskable"), ("icon-maskable-512.png", "512x512", "maskable"))
	]
	body = {
		"name": s.estate_name + spec["suffix"], "short_name": (s.estate_name + spec["suffix"])[:30],
		"start_url": spec["start_url"], "scope": spec["start_url"], "display": "standalone",
		"background_color": s.colour, "theme_color": s.colour, "icons": icons,
	}
	frappe.response["type"] = "binary"
	frappe.response["filename"] = "manifest.json"  # served as application/json, inline
	frappe.response["filecontent"] = json.dumps(body).encode()
	frappe.response["display_content_as"] = "inline"


def sync_site(doc=None, method=None):
	"""Estate Settings on_update: Frappe's own site-wide names follow the estate. The sign-in page, its emails and
	the browser title use app_name; every email ends with the estate's footer (email_footer_address)."""
	company = doc.name if doc is not None else None
	if company and estate_company() != company:
		return  # a second estate on the site does not rename it
	s = settings(company)
	if frappe.db.get_default("email_footer_address") != s.email_footer:
		frappe.db.set_default("email_footer_address", s.email_footer)
	if frappe.db.get_single_value("Website Settings", "app_name") != s.portal_title:
		frappe.db.set_single_value("Website Settings", "app_name", s.portal_title)
	if frappe.db.get_single_value("System Settings", "app_name") != s.estate_name:
		frappe.db.set_single_value("System Settings", "app_name", s.estate_name)


def ensure_mail_defaults(*_args):
	"""after_install and after_migrate, so on every site, new ones included: no "Sent via ERPNext" footer on any message (the
	estate's own footer, email_footer_address, still ends each mail)."""
	if not frappe.db.get_single_value("System Settings", "disable_standard_email_footer"):
		frappe.db.set_single_value("System Settings", "disable_standard_email_footer", 1)
	frappe.db.set_default("disable_standard_email_footer", 1)  # Frappe reads the footer switch as a default


SUPPORT_PLACEHOLDER = "support@flexsourceltd.com"


def reply_to_address() -> str:
	"""Where a reply to resident or renter mail goes: the estate office from the tenant's settings; with none set, the
	support address (config `estavo_support_email`, else a placeholder) and a warning in the log. Never the noreply box."""
	office = settings().office_email
	if office:
		return office
	from estate_ops.channel import logger

	address = frappe.conf.get("estavo_support_email") or SUPPORT_PLACEHOLDER
	logger("estate_ops.mail").warning("%s has no estate office e-mail in its settings: replies go to %s", frappe.local.site, address)
	return address


def _role_of(address: str) -> str | None:
	"""Which of the platform's three senders (alerts, billing, noreply) an address belongs to on this site, if any."""
	from estate_ops import mailsetup

	for role, account in mailsetup.ROLES.items():
		if (frappe.db.get_value("Email Account", {"email_account_name": account}, "email_id") or "").lower() == address.lower():
			return role
	return None


def _set_header(message: str, header: str, value: str) -> str:
	"""Replace (or add) one header of a stored message; the value is encoded the way a mail client would."""
	import re
	from email.header import Header

	encoded = value if value.isascii() else Header(value, "utf-8").encode()
	head, sep, body = message.partition("\r\n\r\n")
	pattern = re.compile(rf"^{header}:[^\r\n]*(?:\r\n[ \t][^\r\n]*)*", re.I | re.M)
	line = f"{header}: {encoded}"
	head = pattern.sub(lambda _m: line, head, count=1) if pattern.search(head) else head + "\r\n" + line
	return head + sep + body


def apply_sender_name(doc, method=None):
	"""Email Queue before_insert: the platform's mail goes out under its role's name (alerts: "ESTAVO Alerts", billing:
	"Flexsource Billing"); everything else the system sends to residents and renters goes out as "<Estate name> via ESTAVO"
	with Reply-To the estate office, so a reply reaches people and not the noreply box. A sender that already carries a
	person's name (a staff reply from the desk) keeps it."""
	from email.utils import formataddr, parseaddr

	from estate_ops import mailsetup

	name, address = parseaddr(doc.sender or "")
	if not address:
		return
	generic = {"", "notification", "notifications", "administrator", PRODUCT.lower()}
	accounts = {n.lower() for n in frappe.get_all("Email Account", pluck="name")}
	if name.strip().lower() not in generic | accounts:
		return
	role = _role_of(address)
	shown = mailsetup.DISPLAY.get(role) or f"{settings().sender_name} via {PRODUCT}"
	doc.sender = formataddr((shown, address))
	if doc.get("message"):
		doc.message = _set_header(doc.message, "From", doc.sender)
		if not mailsetup.DISPLAY.get(role):
			doc.message = _set_header(doc.message, "Reply-To", reply_to_address())


@frappe.whitelist()
def scan_site() -> list:
	"""Spec section 7 acceptance: where this site's settings and configuration records name the estate the code was
	forked from. Returns "<doctype> <name>: <field>" for each hit (empty: clean). System Manager only."""
	from estate_ops.utils.forked_names import PATTERN as pattern

	frappe.only_for("System Manager")
	hits = []
	for row in frappe.db.sql("select doctype, field, value from tabSingles", as_dict=True):
		if row.value and pattern.search(str(row.value)):
			hits.append(f"{row.doctype}: {row.field}")
	for doctype in ("Workspace", "Estate Settings", "Company", "Print Format", "Email Template", "Notification",
		"Number Card", "Web Page", "Website Sidebar", "Portal Menu Item", "Navbar Item", "Item", "Mode of Payment", "User"):
		if not frappe.db.table_exists(doctype):
			continue
		meta = frappe.get_meta(doctype)
		fields = ["name"] + [f.fieldname for f in meta.fields if f.fieldtype in ("Data", "Small Text", "Text", "Text Editor",
			"Long Text", "HTML Editor", "Code", "Markdown Editor", "Select") and not f.is_virtual]
		for doc in frappe.get_all(doctype, fields=fields):
			for field in fields:
				if doc.get(field) and pattern.search(str(doc.get(field))):
					hits.append(f"{doctype} {doc.name}: {field}")
	return hits
