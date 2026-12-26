"""Features and entitlements (spec 8.3): every feature declared once, off unless ESTAVO Master grants it.

* `FEATURES`: each feature's key, description, the release it came in, whether it is a service (8.1: an estate switch
  within the grant) and its optional `on_enable` hook (an idempotent one-off set-up, run when it is granted).
* What a tenant may use is the signed entitlements document in site_config.json (`estavo_entitlements`), written by
  `ops/features.py` through `ops/license.py`. Only the Master can change it: no desk form, REST call or database edit
  reaches it, and a forged or altered document is rejected.
* A missing or invalid document grants only the tenant type's base set, and Flexsource is alerted (once).
* `feature_enabled(key)` backs every guard. For a service, `services.service_enabled(company, code)` adds the
  estate's own switch. Revoking keeps the data; granting again resumes.
"""

import frappe

CONF = "estavo_entitlements"
CONF_INVALID_SINCE = "estavo_entitlements_invalid_since"
CACHE_KEY = "estavo_entitlements_state"
CACHE_SECONDS = 300

from estate_ops.feature_list import BASE  # noqa: E402
from estate_ops.feature_list import FEATURES as _DECLARED  # noqa: E402

FEATURES = {key: frappe._dict(value) for key, value in _DECLARED.items()}


def tenant_type() -> str:
	kind = (frappe.conf.get("estavo_tenant_type") or "estate").strip().lower()
	return kind if kind in BASE else "estate"


def base_set(kind: str | None = None) -> frozenset:
	return BASE[kind or tenant_type()]


def _verified_grants() -> tuple:
	"""(grants, reason): the signed grants for this site, or the base set and why."""
	from estate_ops.licensing import entitlements, keys

	conf = frappe.get_site_config()
	raw = conf.get(CONF)
	if not raw and frappe.flags.in_test:
		return base_set(), "test site: base set"  # tests set the grants they test themselves
	try:
		if not raw:
			raise entitlements.EntitlementsInvalid("no entitlements installed")
		payload = entitlements.verify(raw, keys.PUBLIC_KEYS, site=frappe.local.site)
	except entitlements.EntitlementsInvalid as e:
		_alert_once(str(e))
		return base_set(), str(e)
	if conf.get(CONF_INVALID_SINCE):
		from frappe.installer import update_site_config

		update_site_config(CONF_INVALID_SINCE, None)
	return frozenset(payload["grants"]) & frozenset(FEATURES), "signed"


def granted() -> frozenset:
	"""The features this site may use, verified once per request and cached for a few minutes."""
	if frappe.flags.in_test:
		# a test changes the tenant type and the grants between cases (a conf patch, a signed document), so the answer is kept only for the same
		# tenant type and the same document: cheap enough for the thousands of permission checks a test makes, and never the previous case's answer.
		sig = (frappe.conf.get("estavo_tenant_type"), str(frappe.conf.get(CONF)))
		mem = getattr(frappe.local, "estavo_test_grants", None)
		if mem and mem[0] == sig:
			return mem[1]
		grants = _verified_grants()[0]
		frappe.local.estavo_test_grants = (sig, grants)
		return grants
	local = getattr(frappe.local, "estavo_grants", None)
	if local is not None:
		return local
	cached = frappe.cache.get_value(CACHE_KEY)
	if cached is not None:
		grants = frozenset(cached)
	else:
		grants, _ = _verified_grants()
		frappe.cache.set_value(CACHE_KEY, sorted(grants), expires_in_sec=CACHE_SECONDS)
	frappe.local.estavo_grants = grants
	return grants


def feature_enabled(key: str) -> bool:
	if key not in FEATURES:
		raise KeyError(key)
	return key in granted()


def _alert_once(reason: str):
	from frappe.installer import update_site_config

	if frappe.get_site_config().get(CONF_INVALID_SINCE):
		return
	update_site_config(CONF_INVALID_SINCE, frappe.utils.today())
	title = f"ESTAVO entitlements invalid on {frappe.local.site}"
	frappe.log_error(title=title, message=f"{reason}. The site has only its tenant type's base set until they are reissued.")
	to = frappe.get_conf().get("estavo_platform_alert_email")
	if to:
		frappe.sendmail(recipients=[to], subject=title, message=f"{reason} on {frappe.local.site}.", now=True)


def clear_cache():
	frappe.cache.delete_value(CACHE_KEY)
	frappe.local.estavo_grants = None
	frappe.local.estavo_test_grants = None


# --- for ops/features.py (bench execute) ------------------------------------------------------------------------------

def run_on_enable(key: str):
	"""After a grant: the feature's one-off set-up, if it has one (idempotent), then the desk follows the new grants."""
	clear_cache()
	hook = FEATURES[key].get("on_enable")
	if hook:
		frappe.get_attr(hook)()
	from estate_ops import services

	services.apply_visibility()
	frappe.db.commit()
	print(f"{key}: enabled")


def status_for_ops():
	clear_cache()
	grants, reason = _verified_grants()
	import json

	print(json.dumps({"grants": sorted(grants), "source": reason}))


def after_change():
	"""After a revoke (or the first grant at provisioning): the new grants take effect and the desk follows them."""
	clear_cache()
	from estate_ops import services

	services.apply_visibility()
	frappe.db.commit()
	print("entitlements applied")
