"""Tests must never run against a live site: Frappe's test runner loads hundreds of fixture
records (companies, accounts, fiscal years, customers, users) into whatever site it targets.
That happened to production on 2026-11-03. Only sites named ``*.local`` (or flagged with the
``estate_test_site`` site config) may run tests."""

import frappe

MESSAGE = (
	"Refusing to run tests on {site!r}: it is not a test site. Run them only on test-estate.local "
	"(sites named *.local, or with estate_test_site set). Tests load fixture records into the site."
)


def is_test_site(site: str | None = None) -> bool:
	site = site or frappe.local.site or ""
	return site.endswith(".local") or bool(frappe.conf.get("estate_test_site"))


def before_tests():
	"""Hook: runs before any test run (``bench run-tests``) on any app."""
	if not is_test_site():
		raise RuntimeError(MESSAGE.format(site=frappe.local.site))
	# the suite creates far more than Frappe's 60 users a minute
	frappe.local.conf.throttle_user_limit = max(int(frappe.local.conf.get("throttle_user_limit") or 0), 100000)
	complete_setup()


def complete_setup():
	"""A fresh test site (CI's, or a new local one) has ERPNext installed but its setup wizard not run: no Party Types,
	INR as the default currency. Finish it the way provisioning does, for a Nigerian estate. Test sites only."""
	if frappe.is_setup_complete():
		_repair_marked_complete_site()
		return
	from frappe.desk.page.setup_wizard.setup_wizard import setup_complete
	from frappe.utils import getdate, nowdate

	year = getdate(nowdate()).year
	frappe.set_user("Administrator")
	result = setup_complete({
		"language": "English", "country": "Nigeria", "timezone": "Africa/Lagos", "currency": "NGN",
		"company_name": "ESTAVO Test Estate", "company_abbr": "ETE", "chart_of_accounts": "Standard",
		"fy_start_date": f"{year}-01-01", "fy_end_date": f"{year}-12-31", "setup_demo": 0, "enable_telemetry": 0,
	})
	if (result or {}).get("status") != "ok" or not frappe.is_setup_complete():
		raise RuntimeError(f"the test site's setup did not complete: {result}")
	frappe.db.commit()


def before_insert(doc, method=None):
	"""Doc event on every insert: while Frappe is in test mode on a non-test site, nothing is written.
	Covers ``--skip-before-tests`` and the ``CI`` environment variable, which bypass the other gates."""
	if frappe.flags.in_test and not is_test_site():
		frappe.throw(MESSAGE.format(site=frappe.local.site))


def _repair_marked_complete_site():
	"""A test site can be marked set up without ERPNext's fixtures or a Nigerian default (one was, 18 Dec: no Party
	Type at all, INR the default currency). Put in what the suite relies on; idempotent."""
	if not frappe.db.count("Party Type"):
		from erpnext.setup.setup_wizard.operations import install_fixtures

		install_fixtures.install("Nigeria")
	if frappe.db.get_default("currency") != "NGN":
		frappe.db.set_default("currency", "NGN")
		frappe.db.set_default("country", "Nigeria")
		frappe.db.set_single_value("Global Defaults", {"default_currency": "NGN", "country": "Nigeria"})
	if frappe.db.get_single_value("System Settings", "currency") != "NGN":
		frappe.db.set_single_value("System Settings", {"currency": "NGN", "country": "Nigeria", "time_zone": "Africa/Lagos"})
	frappe.db.commit()
