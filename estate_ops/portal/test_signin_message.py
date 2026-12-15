"""Every failed password sign-in shows the same message, whether or not the account exists or has a password."""

import frappe
from frappe.auth import LoginManager
from frappe.tests import IntegrationTestCase

from estate_ops.portal import signin
from estate_ops.utils.estate_test_fixtures import make_company, set_estate_setting

OFF = ("Invalid login. If you've never set a password, use \"Login with Email Link\". Primary residents and deputies can also "
	"send LOGIN or RESET to the estate WhatsApp number +234 707 200 0089.")
ON = OFF.replace("Primary residents and deputies", "Primary residents, deputies and landlords")


def failed_sign_in(user, password="not-the-password"):
	frappe.local.message_log = []
	frappe.form_dict.cmd = "login"
	frappe.local.request_ip = "203.0.113.50"
	manager = LoginManager.__new__(LoginManager)
	try:
		try:
			manager.authenticate(user, password)
		except frappe.AuthenticationError:
			return [m.get("message") for m in frappe.local.message_log]
		raise AssertionError("the sign-in was accepted")
	finally:
		frappe.form_dict.pop("cmd", None)
		frappe.local.message_log = []


class TestSignInMessage(IntegrationTestCase):
	def setUp(self):
		self.company = make_company("Sign-in Message Test Co")

	def test_an_unknown_account_gets_the_message_without_landlords_while_the_landlord_portal_is_off(self):
		set_estate_setting(self, self.company, enable_landlord_portal=0)
		for other in frappe.get_all("Estate Settings", filters={"company": ["!=", self.company], "enable_landlord_portal": 1}, pluck="name"):
			self.skipTest(f"{other} has the landlord portal on")
		self.assertEqual(failed_sign_in(f"nobody.{frappe.generate_hash(length=6)}@example.com"), [OFF])

	def test_the_message_names_landlords_while_the_landlord_portal_is_on(self):
		set_estate_setting(self, self.company, enable_landlord_portal=1)
		self.assertEqual(failed_sign_in(f"nobody.{frappe.generate_hash(length=6)}@example.com"), [ON])

	def test_an_account_that_exists_gets_exactly_the_same_words_whatever_its_password(self):
		set_estate_setting(self, self.company, enable_landlord_portal=1)
		email = f"signin.{frappe.generate_hash(length=6)}@example.com"
		frappe.get_doc({"doctype": "User", "email": email, "first_name": "Sign", "send_welcome_email": 0, "new_password": "A-Long-Passphrase-2026!"}).insert(ignore_permissions=True)
		never_set = f"nopass.{frappe.generate_hash(length=6)}@example.com"
		frappe.get_doc({"doctype": "User", "email": never_set, "first_name": "Never", "send_welcome_email": 0}).insert(ignore_permissions=True)
		self.assertEqual(failed_sign_in(email), [ON])
		self.assertEqual(failed_sign_in(never_set), [ON])
		self.assertEqual(failed_sign_in(email, "x" * 12), failed_sign_in(f"nobody.{frappe.generate_hash(length=6)}@example.com"))

	def test_the_message_is_added_only_to_a_sign_in_request(self):
		frappe.local.message_log = []
		frappe.local.request_ip = "203.0.113.51"
		manager = LoginManager.__new__(LoginManager)
		with self.assertRaises(frappe.AuthenticationError):
			manager.fail("Anything", user="x@example.com")  # no cmd=login
		self.assertEqual(frappe.local.message_log, [])

	def test_the_wrapper_is_installed_once(self):
		before = LoginManager.fail
		signin.install()
		signin.install()
		self.assertIs(LoginManager.fail, before)
