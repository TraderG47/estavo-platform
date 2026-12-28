"""The check account: made on staging sites only, disabled anywhere else, an admin-only account, its password set from standard input and only on staging."""
import io
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops import channel, check_account


class TestCheckAccount(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(frappe.db.rollback)
		if frappe.db.exists("User", check_account.EMAIL):
			frappe.delete_doc("User", check_account.EMAIL, force=True, ignore_permissions=True)

	def conf(self, **values):
		p = patch.dict(frappe.local.conf, values)
		p.start()
		self.addCleanup(p.stop)

	def test_a_staging_site_gets_an_enabled_system_manager_that_is_admin_only(self):
		self.conf(estavo_staging=1)
		check_account.apply()
		user = frappe.get_doc("User", check_account.EMAIL)
		self.assertEqual((user.enabled, user.user_type), (1, "System User"))
		self.assertIn("System Manager", frappe.get_roles(check_account.EMAIL))
		self.assertTrue(channel.is_admin_only(check_account.EMAIL), "refused on the public path like the other operators")

	def test_a_customer_site_never_gets_one(self):
		self.conf(estavo_staging=0)
		check_account.apply()
		self.assertFalse(frappe.db.exists("User", check_account.EMAIL))

	def test_one_that_somehow_exists_on_a_customer_site_is_disabled(self):
		self.conf(estavo_staging=1)
		check_account.apply()
		self.conf(estavo_staging=0)
		with patch.object(frappe.db, "commit"):
			check_account.apply()
		self.assertEqual(frappe.db.get_value("User", check_account.EMAIL, "enabled"), 0)

	def test_the_password_is_set_from_standard_input_on_staging_only(self):
		self.conf(estavo_staging=0)
		with patch("sys.stdin", io.StringIO("p" * 40)), self.assertRaises(frappe.PermissionError):
			check_account.set_password()
		self.conf(estavo_staging=1)
		with patch("sys.stdin", io.StringIO("short")), self.assertRaises(frappe.ValidationError):
			check_account.set_password()
		with patch("sys.stdin", io.StringIO("Zq7-" + "k3Lm9x" * 6)), patch.object(frappe.db, "commit"):
			check_account.set_password()
		from frappe.utils.password import check_password

		self.assertEqual(check_password(check_account.EMAIL, "Zq7-" + "k3Lm9x" * 6), check_account.EMAIL)

	def test_the_site_cannot_take_a_password_that_is_not_there(self):
		self.conf(estavo_staging=1)
		with patch("sys.stdin", io.StringIO("")), self.assertRaises(frappe.ValidationError):
			check_account.set_password()

	def test_the_account_is_made_with_validation_on_as_it_is_on_a_real_site(self):
		"""Frappe refuses `.invalid` addresses except while tests run (frappe.in_test), which is how an address it refuses first failed a real migrate."""
		self.conf(estavo_staging=1)
		with patch.object(frappe, "in_test", False), patch.object(frappe, "log_error") as logged:
			check_account._apply()
		logged.assert_not_called()
		self.assertTrue(frappe.db.exists("User", check_account.EMAIL))

	def test_a_failure_to_make_the_account_never_stops_a_migrate(self):
		self.conf(estavo_staging=1)
		with patch.object(check_account, "_apply", side_effect=RuntimeError("boom")), patch.object(frappe, "log_error") as logged:
			check_account.apply()
		logged.assert_called_once()
