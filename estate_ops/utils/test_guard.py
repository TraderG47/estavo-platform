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


def before_insert(doc, method=None):
	"""Doc event on every insert: while Frappe is in test mode on a non-test site, nothing is written.
	Covers ``--skip-before-tests`` and the ``CI`` environment variable, which bypass the other gates."""
	if frappe.flags.in_test and not is_test_site():
		frappe.throw(MESSAGE.format(site=frappe.local.site))
