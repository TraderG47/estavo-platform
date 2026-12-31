"""Services & modules switches (spec section 8.1).

One function answers every check: `service_enabled(company, code)` = the tenant is entitled to the service AND the
estate has it switched on. A switch that is off is off everywhere:

* hidden: its DocTypes refuse (permission hooks), its workspace links, shortcuts and number cards are taken out of
  the estate's workspaces, its portal pages answer 404 and leave the menu, its reports refuse;
* not charged: billing raises no line for its charge Items;
* no notices: its WhatsApp commands answer as unknown;
* endpoints and jobs stop: its whitelisted and guest endpoints refuse with a plain error, its scheduled jobs return;
* switching off keeps the data: nothing is deleted (access codes still active are expired, after a confirmation
  that names how many), and switching back on resumes from the next run, with no back-billing.

Entitlements (8.3) come from estate_ops/features.py: the Master's signed grants, else the tenant type's base set (the
type is written into the site config at provisioning, `estavo_tenant_type`, which no estate user can change).
"""

import functools
import json
import os

import frappe
from frappe import _

TENANT_TYPES = ("estate", "rental")

SERVICES = {
	"access_codes": frappe._dict(
		label="Access codes and gate",
		field="service_access_codes",
		default={"estate": 1, "rental": 0},
		doctypes=("Access Code", "Access Code Use", "Access Hold", "Gate", "Gate Exit Check", "Gate Guard", "Gate Guard Action Log",
			"Gate Key", "Gate Session", "Manual Gate Entry"),
		reports=("Access Code History", "Gate Duty", "Guards without a Gate Guard record"),
		number_cards=("Active codes today",),
		modules=("estate_ops.access.gate", "estate_ops.access.service", "estate_ops.access.hold", "estate_ops.access.guard_admin",
			"estate_ops.access.guard_keys", "estate_ops.access.qr", "estate_ops.access.checkin_notice", "estate_ops.access.history",
			"estate_ops.access.code_retention", "estate_ops.gate"),
		methods=("estate_ops.portal.actions.codes_report_pdf",),
		pages=("/my-estate/access-codes", "/gate"),
		commands=("CODE", "SPECIAL", "CODES", "CODES_REPORT"),
		item_flag="estate_access_code_charge",
	),
	"fines": frappe._dict(
		label="Infractions and fines",
		field="service_fines",
		default={"estate": 1, "rental": 0},
		doctypes=("Infraction", "Infraction Evidence", "Infraction Type"),
		reports=(),
		number_cards=(),
		modules=("estate_ops.billing.infraction",),
		methods=(),
		pages=(),
		commands=(),
		items=("Fine",),
	),
	"garbage_collection": frappe._dict(
		label="Garbage collection fee",
		field="lawma_enabled",  # the existing switch, renamed in the generic service (8.2)
		default={"estate": 1, "rental": 0},
		doctypes=("LAWMA Defaulter",),
		reports=("LAWMA Defaulters",),
		number_cards=(),
		modules=("estate_ops.billing.lawma",),
		methods=(),
		pages=(),
		commands=(),
		items=("LAWMA Fee",),
	),
	"levies": frappe._dict(
		label="Levies",
		field="service_levies",
		default={"estate": 1, "rental": 1},
		doctypes=("Levy Run",),
		reports=(),
		number_cards=(),
		modules=("estate_ops.billing.levy",),
		methods=(),
		pages=(),
		commands=(),
	),
	"rentals": frappe._dict(
		label="Rent module",
		field="service_rentals",
		default={"estate": 0, "rental": 1},  # on for a rental business; an estate that lets units turns it on (entitled first)
		doctypes=("Lease", "Lease Renter", "Lease Document", "Lease Change Log", "Rent Schedule", "Rent Handover", "Rent Review", "Renewal Offer", "Quit Notice", "Lease Move Out", "Exit Certificate", "Occupancy Snapshot", "Building Payee Change", "Renter Application", "Renter Consent", "Renter ID File", "Renter ID View"),  # the owners are a child table of Building: they follow the building
		reports=(),
		number_cards=(),
		modules=("estate_ops.rentals.owners", "estate_ops.rentals.occupancy", "estate_ops.rentals.leases", "estate_ops.rentals.payee", "estate_ops.rentals.applications", "estate_ops.rentals.verification"),
		methods=(),
		pages=(),
		commands=(),
	),
	"isp_netavo": frappe._dict(
		label="ISP integration (NETAVO)",
		field="service_isp_netavo",
		default={"estate": 0, "rental": 0},  # assigned by the Master, connected by Flexsource, then switched on by the estate
		doctypes=("ISP Service Link", "ISP Hold", "ISP Outbox", "ISP Call Log", "ISP Event"),
		reports=(),
		number_cards=(),
		modules=("estate_ops.netavo.service",),
		methods=(),
		pages=(),
		commands=(),
	),
	"ownership_change": frappe._dict(
		label="Change of ownership",
		field="enable_ownership_change",  # the existing lifecycle switch
		default={"estate": 0, "rental": 0},  # needs the landlord portal on first (lifecycle.NEEDS): off until the estate sets it up
		doctypes=("Ownership Change Request", "Ownership Change Owner"),
		reports=(),
		number_cards=(),
		modules=("estate_ops.portal.ownership",),
		methods=(),
		pages=(),
		commands=(),
	),
	"short_let": frappe._dict(
		label="Short-let units",
		field="enable_short_let",  # the existing lifecycle switch
		default={"estate": 0, "rental": 0},
		doctypes=(),
		reports=(),
		number_cards=(),
		modules=("estate_ops.portal.shortlet",),
		methods=(),
		pages=(),
		commands=(),
	),
	"move_out": frappe._dict(
		label="Move-out workflow",
		field="service_move_out",
		default={"estate": 1, "rental": 0},
		doctypes=("Move Out Request", "Move Out Person"),
		reports=(),
		number_cards=("Move-outs awaiting landlord",),
		modules=("estate_ops.portal.moveout",),
		methods=(),
		pages=(),
		commands=(),
	),
}


UNAVAILABLE = "This service is not available on this site."


class ServiceOff(frappe.PermissionError):
	pass


# --- the one check --------------------------------------------------------------------------------------------------

def tenant_type() -> str:
	kind = (frappe.conf.get("estavo_tenant_type") or "estate").strip().lower()
	return kind if kind in TENANT_TYPES else "estate"


def entitled(code: str) -> bool:
	"""Granted by ESTAVO Master in the site's signed entitlements (8.3), else in its tenant type's base set."""
	from estate_ops import features

	return features.feature_enabled(code)


def _estate(company: str | None) -> str | None:
	from estate_ops import branding

	return branding.estate_company(company)


def service_enabled(company: str | None, code: str) -> bool:
	"""Entitled (8.3) AND switched on in the estate's Estate Settings. An estate without settings has the defaults."""
	service = SERVICES[code]
	if not entitled(code):
		return False
	company = _estate(company)
	if company and frappe.db.exists("Estate Settings", company):
		value = frappe.db.get_value("Estate Settings", company, service.field)
		if value is not None:
			return bool(int(value))
	return bool(service.default[tenant_type()])


def any_enabled(code: str) -> bool:
	"""For site-wide checks (jobs, endpoints without a company): on for at least one estate of the site."""
	companies = frappe.get_all("Estate Settings", pluck="name") or [None]
	return any(service_enabled(company, code) for company in companies)


def require(code: str, company: str | None = None):
	"""Refuse with a plain error when the service is off."""
	if not (service_enabled(company, code) if company else any_enabled(code)):
		frappe.throw(_(UNAVAILABLE), ServiceOff)


def job(code: str):
	"""Decorator for a scheduled job of a service: returns at once while the service is off on the site."""
	def wrap(fn):
		@functools.wraps(fn)
		def inner(*args, **kwargs):
			if not any_enabled(code):
				return None
			return fn(*args, **kwargs)
		inner.estavo_service = code
		return inner
	return wrap


# --- lookups ---------------------------------------------------------------------------------------------------------

def service_of_doctype(doctype: str) -> str | None:
	return next((code for code, s in SERVICES.items() if doctype in s.doctypes), None)


def service_of_method(method: str) -> str | None:
	for code, s in SERVICES.items():
		if method in s.methods or any(method == m or method.startswith(m + ".") for m in s.modules):
			return code
	return None


def service_of_report(report: str) -> str | None:
	for code, s in SERVICES.items():
		if report in s.reports:
			return code
	ref = frappe.db.get_value("Report", report, "ref_doctype") if report and frappe.db.exists("Report", report) else None
	return service_of_doctype(ref) if ref else None


def service_of_path(path: str) -> str | None:
	path = (path or "").split("?")[0].rstrip("/") or "/"
	for code, s in SERVICES.items():
		if any(path == p or path.startswith(p + "/") for p in s.pages):
			return code
	return None


def service_of_command(command_id: str) -> str | None:
	return next((code for code, s in SERVICES.items() if command_id in s.commands), None)


def command_enabled(command_id: str, company: str | None = None) -> bool:
	code = service_of_command(command_id)
	return code is None or service_enabled(company, code)


def charge_enabled(item: str, company: str | None = None) -> bool:
	"""Whether a charge Item may be billed: not while the service it belongs to is off."""
	for code, s in SERVICES.items():
		if item in s.get("items", ()) or (s.get("item_flag") and _item_flag(item, s.item_flag)):
			if not service_enabled(company, code):
				return False
	return True


def off_items(company: str | None = None) -> set:
	"""The charge Items not billed on this estate because their service is off (one query per off service)."""
	out = set()
	for code, s in SERVICES.items():
		if service_enabled(company, code):
			continue
		out |= set(s.get("items", ()))
		if s.get("item_flag") and frappe.get_meta("Item").has_field(s.item_flag):
			out |= set(frappe.get_all("Item", filters={s.item_flag: 1}, pluck="name"))
	return out


def _item_flag(item: str, flag: str) -> bool:
	meta = frappe.get_meta("Item")
	return meta.has_field(flag) and bool(frappe.db.get_value("Item", item, flag))


def page_enabled(path: str, company: str | None = None) -> bool:
	code = service_of_path(path)
	return code is None or (service_enabled(company, code) if company else any_enabled(code))


def state(company: str | None = None) -> dict:
	"""Per service: label, entitled, on (for the Estate Settings form and the Subscription page)."""
	company = _estate(company)
	return {code: {"label": s.label, "field": s.field, "entitled": entitled(code), "on": service_enabled(company, code)}
		for code, s in SERVICES.items()}


# --- enforcement hooks -----------------------------------------------------------------------------------------------

def has_permission(doc, ptype=None, user=None, debug=False):
	"""has_permission hook for every service DocType: nobody reads or writes it while the service is off."""
	doctype = doc if isinstance(doc, str) else doc.doctype
	code = service_of_doctype(doctype)
	if not code:
		return True
	company = None if isinstance(doc, str) else doc.get("company")
	# Frappe treats a controller answer of None as a refusal ("controllers can only deny": only a truthy answer lets the normal role rules decide),
	# so "no objection" is True, never None
	return bool(service_enabled(company, code) if company else any_enabled(code))


def _query_for(code):
	"""permission_query_conditions hook: an empty list while the service is off. Frappe passes no doctype, so there is
	one function per service (query_access_codes, query_fines, query_move_out)."""

	def query(user=None, doctype=None):
		return None if any_enabled(code) else "1=0"
	query.__name__ = f"query_{code}"
	return query


for _code in SERVICES:
	globals()[f"query_{_code}"] = _query_for(_code)


def before_request():
	"""Hook: endpoints, reports and portal pages of a switched-off service refuse before any of their code runs."""
	request = getattr(frappe.local, "request", None)
	if request is None:
		return
	path = request.path or ""
	code = None
	if path.startswith("/api/method/"):
		method = path[len("/api/method/"):]
		code = service_of_method(method)
		if not code and method in ("frappe.desk.query_report.run", "frappe.desk.query_report.get_script",
				"frappe.desk.query_report.export_query", "frappe.desk.reportview.get"):
			form = frappe.local.form_dict or {}
			code = service_of_report(form.get("report_name")) or (service_of_doctype(form.get("doctype")) if form.get("doctype") else None)
	elif path.startswith("/api/resource/"):
		code = service_of_doctype(path[len("/api/resource/"):].split("/")[0].replace("%20", " "))
	else:
		code = service_of_path(path)
	if code and not any_enabled(code):
		if path.startswith("/api/"):
			frappe.throw(_(UNAVAILABLE), ServiceOff)
		raise frappe.PageDoesNotExistError


# --- the Estate Settings switches ------------------------------------------------------------------------------------

def defaults_for(kind: str | None = None) -> dict:
	kind = kind or tenant_type()
	return {s.field: s.default[kind] for s in SERVICES.values()}


def apply_defaults(company: str, kind: str | None = None):
	"""At provisioning: the tenant type's defaults (8.1). Afterwards only the estate changes them."""
	frappe.db.set_value("Estate Settings", company, defaults_for(kind), update_modified=False)
	apply_visibility()


def validate_settings(doc, method=None):
	"""Estate Settings validate: an unentitled service stays off; switching access codes off with codes still active
	needs the confirmation (switch_off) that names how many and expires them."""
	before = doc.get_doc_before_save()
	for code, s in SERVICES.items():
		if not doc.meta.has_field(s.field):
			continue
		if int(doc.get(s.field) or 0) and not entitled(code):
			if before is None or int(before.get(s.field) or 0):
				doc.set(s.field, 0)  # a new record, or a value left from before the grant was withdrawn: what the site may have
			else:
				frappe.throw(_("{0} is not part of this site's subscription.").format(s.label), ServiceOff)
		was = int(before.get(s.field) or 0) if before else int(s.default[tenant_type()])
		if code == "access_codes" and was and not int(doc.get(s.field) or 0) and not doc.flags.estavo_codes_confirmed:
			active = active_codes(doc.name)
			if active:
				frappe.throw(_("{0} access codes are still active. Use \"Switch off access codes\" to confirm: they will be "
					"expired (kept, with the reason recorded).").format(active))


def on_settings_update(doc, method=None):
	apply_visibility()


def active_codes(company: str) -> int:
	return frappe.db.count("Access Code", {"company": company, "status": "Active"}) if frappe.db.table_exists("Access Code") else 0


@frappe.whitelist(methods=["POST"])
def switch_off_access_codes(company: str, confirm: int):
	"""The confirmed switch-off: `confirm` must be the number of active codes the person was shown. They are expired,
	kept with the reason recorded; then the service is switched off."""
	from estate_ops.roles import ADMIN

	if not ({ADMIN, "System Manager"} & set(frappe.get_roles())):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	active = active_codes(company)
	if int(confirm) != active:
		frappe.throw(_("{0} access codes are active now, not {1}. Check again and confirm.").format(active, confirm))
	reason = f"Access codes switched off by {frappe.session.user}"
	for name in frappe.get_all("Access Code", filters={"company": company, "status": "Active"}, pluck="name"):
		frappe.db.set_value("Access Code", name, {"status": "Expired", "cancel_reason": reason}
			if frappe.get_meta("Access Code").has_field("cancel_reason") else {"status": "Expired"})
		frappe.get_doc("Access Code", name).add_comment("Info", reason)
	doc = frappe.get_doc("Estate Settings", company)
	doc.set(SERVICES["access_codes"].field, 0)
	doc.flags.estavo_codes_confirmed = True
	doc.save()
	return {"expired": active}


# --- desk visibility -------------------------------------------------------------------------------------------------

def _fixture_workspaces() -> list:
	path = os.path.join(os.path.dirname(__file__), "fixtures", "workspace.json")
	with open(path) as f:
		return json.load(f)


def _off_sets():
	off = [s for code, s in SERVICES.items() if not any_enabled(code)]
	doctypes = {d for s in off for d in s.doctypes}
	reports = {r for s in off for r in s.reports}
	cards = {c for s in off for c in s.number_cards}
	return doctypes, reports, cards


def apply_visibility():
	"""Rebuild the estate's workspaces from their fixtures, without the blocks and links of switched-off services.
	Deterministic: switching a service back on restores exactly what the release ships."""
	doctypes, reports, cards = _off_sets()
	hidden_names = doctypes | reports
	for fixture in _fixture_workspaces():
		name = fixture["name"]
		if not frappe.db.exists("Workspace", name):
			continue
		shortcuts = {s.get("label"): s for s in fixture.get("shortcuts", [])}
		blocks = []
		for block in json.loads(fixture.get("content") or "[]"):
			data = block.get("data", {})
			if block.get("type") == "shortcut":
				target = shortcuts.get(data.get("shortcut_name"), {}).get("link_to")
				if target in hidden_names:
					continue
			if block.get("type") == "number_card" and data.get("number_card_name") in cards:
				continue
			blocks.append(block)
		content = json.dumps(blocks)
		if frappe.db.get_value("Workspace", name, "content") != content:
			frappe.db.set_value("Workspace", name, "content", content, update_modified=False)
		for link in frappe.get_all("Workspace Link", filters={"parent": name, "parenttype": "Workspace", "type": "Link"},
				fields=["name", "link_to", "hidden"]):
			want = 1 if link.link_to in hidden_names else 0
			if int(link.hidden or 0) != want:
				frappe.db.set_value("Workspace Link", link.name, "hidden", want, update_modified=False)
	frappe.clear_cache()
