"""The licence on this site (spec 9): read from site_config.json, verified, evaluated for today, cached.

Tenant users never see or change the licence document: it is not in the database and not in any DocType. They see
its state, read-only, on the Subscription page (`get_status`) and in the desk banner (`boot_session`)."""

import datetime as dt
import json

import frappe
from frappe.utils import getdate, nowdate

from estate_ops.licensing import core, keys

CONF_LICENCE = "estavo_licence"
CONF_INVALID_SINCE = "estavo_licence_invalid_since"     # the day a missing/invalid licence was first seen
CONF_LAST_GRACE = "estavo_licence_last_grace_weeks"     # the last valid licence's grace, for that case
CACHE_KEY = "estavo_licence_state"
CACHE_SECONDS = 300
VIEW_ROLES = ("System Manager", "Estate Administrator", "Estate President")
_DATE_FIELDS = ("start", "expiry", "cutoff_on", "grace_until", "hold_from", "credit_since", "credit_until")
CREDIT_KEY = "estavo_credit_snapshot"  # the last answer of estavo-hooks about the licence credit (estate_ops.licensing.credit)


def _today() -> dt.date:
	return getdate(nowdate())  # the site's own time zone


def _from_cache(data: dict) -> core.State:
	fields = {f.name for f in core.dataclasses.fields(core.State)}
	kw = {k: v for k, v in data.items() if k in fields}
	for k in _DATE_FIELDS:
		if kw.get(k):
			kw[k] = dt.date.fromisoformat(kw[k])
	return core.State(**kw)


def state() -> core.State:
	"""Today's licence state for this site, cached for a few minutes (cleared when a licence is installed)."""
	today = _today()
	cached = frappe.cache.get_value(CACHE_KEY)
	if cached and cached.get("_day") == today.isoformat():
		return _from_cache(cached)
	st = _compute(today)
	frappe.cache.set_value(CACHE_KEY, dict(st.as_dict(), _day=today.isoformat()), expires_in_sec=CACHE_SECONDS)
	return st


def _compute(today: dt.date) -> core.State:
	from frappe.installer import update_site_config

	conf = frappe.get_site_config()
	raw = conf.get(CONF_LICENCE)
	if not raw and frappe.flags.in_test:
		# a test site has no licence: tests run as if licensed and set the state they test themselves
		return core.State(status="active", valid=True, serial="TEST", method="company", mode="perpetual")
	if conf.get("estavo_console"):
		# the Master console is the platform's own site, not a licensed estate: never in grace, never held, never alerting
		return core.State(status="active", valid=True, serial="CONSOLE", method="company", mode="perpetual")
	try:
		if not raw:
			raise core.LicenceInvalid("no licence installed")
		payload = core.verify(raw, keys.PUBLIC_KEYS, site=frappe.local.site)
	except core.LicenceInvalid as e:
		since = conf.get(CONF_INVALID_SINCE)
		if not since:
			since = today.isoformat()
			update_site_config(CONF_INVALID_SINCE, since)
			_alert_flexsource(str(e))
		return core.evaluate(None, today=today, invalid_reason=str(e), invalid_since=dt.date.fromisoformat(since),
		                     fallback_grace_weeks=conf.get(CONF_LAST_GRACE) or core.FALLBACK_GRACE_WEEKS)
	if conf.get(CONF_INVALID_SINCE):
		update_site_config(CONF_INVALID_SINCE, None)
	if conf.get(CONF_LAST_GRACE) != payload["grace_weeks"]:
		update_site_config(CONF_LAST_GRACE, payload["grace_weeks"])
	return core.apply_credit(core.evaluate(payload, today=today), payload, frappe.cache.get_value(CREDIT_KEY), today)


def payload() -> dict | None:
	"""This site's verified licence payload (its plan and terms), or None when there is none or it is not genuine."""
	raw = frappe.get_site_config().get(CONF_LICENCE)
	if not raw:
		return None
	try:
		return core.verify(raw, keys.PUBLIC_KEYS, site=frappe.local.site)
	except core.LicenceInvalid:
		return None


def _alert_flexsource(reason: str):
	"""Once, when a missing or invalid licence is first seen: an Error Log entry (read by the platform digest) and an
	email to the platform address in common_site_config.json (`estavo_platform_alert_email`), if one is set."""
	title = f"ESTAVO licence invalid on {frappe.local.site}"
	frappe.log_error(title=title, message=f"{reason}. Grace has started; the site goes on hold when it ends.")
	to = frappe.get_conf().get("estavo_platform_alert_email")
	if to:
		from estate_ops import mailsetup

		frappe.sendmail(recipients=[to], sender=mailsetup.sender("alerts"), subject=title,
		                message=f"{reason}. Grace has started on {frappe.local.site}.", now=True)


def send_ops_alert(subject: str, body: str):
	"""An operations alert from alerts@ to the platform address (`estavo_alert_email` in the common config), for ops/license.py renew-paid."""
	to = frappe.get_conf().get("estavo_alert_email")
	if not to:
		return "no estavo_alert_email set"
	from estate_ops import mailsetup

	frappe.sendmail(recipients=[to], sender=mailsetup.sender("alerts"), subject=subject, message=body.replace("\n", "<br>"), now=True)
	return "sent"


def clear_cache():
	frappe.cache.delete_value(CACHE_KEY)


def status_for_ops():
	"""For ops/license.py show: one JSON line (bench execute prints return values over several lines)."""
	clear_cache()
	st = state()
	raw = frappe.get_site_config().get(CONF_LICENCE)
	out = st.as_dict()
	if isinstance(raw, dict):
		out["issued_at"] = raw.get("payload", {}).get("issued_at")
	print(json.dumps(out, separators=(",", ":")))


def banner_text(st: core.State) -> str:
	"""The desk banner, or "" when there is nothing to say."""
	fmt = lambda d: frappe.utils.formatdate(d) if d else ""  # noqa: E731
	if not st.valid:
		return (f"ESTAVO licence problem: Flexsource has been alerted. The service will "
		        f"be put on hold on {fmt(st.hold_from)} unless it is resolved. Residents are not affected.")
	if st.credit == "hold":
		return core.CREDIT_HOLD_TEXT
	if st.credit == "awaiting_prepayment":
		return core.CREDIT_AWAITING_TEXT
	if st.credit == "grace":
		return (f"ESTAVO prepaid subscription credit is empty. Staff tools will be paused after {fmt(st.credit_until)} unless it is topped up. "
		        "Residents are not affected.")
	if st.status == "grace":
		return (f"ESTAVO licence expired on {fmt(st.expiry)}. Staff tools and new access codes will be paused on {fmt(st.hold_from)}. "
		        f"Residents are not affected. Contact Flexsource for ESTAVO renewal.")
	if st.status == "cutoff":
		return (f"ESTAVO licence expires on {fmt(st.expiry)}. "
		        f"Contact Flexsource for ESTAVO renewal.")
	if st.status == "warning":
		return f"ESTAVO licence expires on {fmt(st.expiry)} ({st.days_left} days). Contact Flexsource for renewal."
	if st.demo:
		return f"Demo until {fmt(st.expiry)}."
	return ""


def boot_session(bootinfo):
	if frappe.session.user == "Guest" or frappe.get_cached_value("User", frappe.session.user, "user_type") != "System User":
		return
	st = state()
	bootinfo.estavo_licence = {"status": st.status, "demo": st.demo, "banner": banner_text(st),
	                           "can_view": bool(set(VIEW_ROLES) & set(frappe.get_roles()))}


@frappe.whitelist()
def get_status() -> dict:
	"""The read-only Subscription page: licence mode, dates and status. Never the licence document itself."""
	frappe.only_for(VIEW_ROLES)
	st = state()
	out = {k: v for k, v in st.as_dict().items() if k != "serial"}
	out["banner"] = banner_text(st)
	from estate_ops import branding, features, services

	grants = features.granted()
	company = branding.estate_company()
	out["features"] = [{"key": key, "label": (services.SERVICES[key].label if key in services.SERVICES else f.description),
		"service": bool(f.service), "on": services.service_enabled(company, key) if key in services.SERVICES else True}
		for key, f in features.FEATURES.items() if key in grants]
	return out
