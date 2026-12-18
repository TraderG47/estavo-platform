from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops.utils import test_guard


class TestTestGuard(IntegrationTestCase):
	def test_only_local_or_flagged_sites_may_run_tests(self):
		self.assertTrue(test_guard.is_test_site("test-estate.local"))
		with patch.object(frappe.local, "conf", frappe._dict()):  # a live site has no estate_test_site flag
			self.assertFalse(test_guard.is_test_site("portal.example-estate.com.ng"))
		with patch.object(frappe.local, "conf", frappe._dict(estate_test_site=1)):
			self.assertTrue(test_guard.is_test_site("ci-site"))

	def test_before_tests_refuses_the_production_site(self):
		with patch.object(frappe.local, "site", "portal.example-estate.com.ng"), patch.object(frappe.local, "conf", frappe._dict()):
			with self.assertRaises(RuntimeError):
				test_guard.before_tests()
		test_guard.before_tests()  # this (test) site is fine

	def test_inserts_are_refused_in_test_mode_on_a_live_site(self):
		doc = frappe._dict(doctype="Customer")
		with patch.object(frappe.local, "site", "portal.example-estate.com.ng"), patch.object(frappe.local, "conf", frappe._dict()):
			with self.assertRaises(frappe.ValidationError):
				test_guard.before_insert(doc)
		test_guard.before_insert(doc)  # allowed on the test site
		frappe.flags.in_test = False
		try:
			with patch.object(frappe.local, "site", "portal.example-estate.com.ng"):
				test_guard.before_insert(doc)  # outside test mode the hook never blocks real work
		finally:
			frappe.flags.in_test = True
