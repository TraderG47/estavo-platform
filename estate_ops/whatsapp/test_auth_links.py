import frappe
from frappe.tests import IntegrationTestCase

from estate_ops.whatsapp.auth_links import generate_login_link, generate_reset_link
from estate_ops.whatsapp.commands import _pay_now_link


class TestAuthLinkScheme(IntegrationTestCase):
	"""Regression coverage for a real incident: WhatsApp's LOGIN/PAY/BALANCE
	replies embed a magic login link (generate_login_link ->
	frappe.www.login._generate_temporary_login_link -> frappe.utils.get_url),
	and get_url() falls back to the inbound webhook request's Host header -
	and http:// - whenever site_config.json has no `host_name`. These links
	are single-use and carry a signed key, so a resident tapping one from a
	stale/incorrect link is a real, hard-to-notice failure mode, not just a
	cosmetic one. host_name must be set (see docs/deploy.md), and these
	tests fail loudly if it ever gets unset again."""

	def setUp(self):
		self.user_email = "test-auth-link-scheme@residents.invalid"
		if frappe.db.exists("User", self.user_email):
			frappe.delete_doc("User", self.user_email, force=True, ignore_permissions=True)
		self.user = frappe.get_doc(
			{
				"doctype": "User",
				"email": self.user_email,
				"first_name": "Auth Link Scheme Test",
				"enabled": 1,
				"send_welcome_email": 0,
				"user_type": "Website User",
			}
		).insert(ignore_permissions=True)
		self.contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": "Auth Link Scheme Test",
				"phone_nos": [{"phone": "0800000"}],
			}
		)
		self.contact.append("email_ids", {"email_id": self.user_email, "is_primary": 1})
		self.contact.insert(ignore_permissions=True)
		frappe.db.set_value("Contact", self.contact.name, "user", self.user_email)

	def tearDown(self):
		frappe.db.rollback()

	def _expected_host(self):
		host_name = frappe.conf.host_name
		self.assertTrue(
			host_name and host_name.startswith("https://"),
			f"host_name must be an https:// URL, got: {host_name!r} - see docs/deploy.md",
		)
		if frappe.local.site == "portal.kingsbayestate.com.ng":
			self.assertEqual(host_name, "https://portal.kingsbayestate.com.ng")
		return host_name

	def test_login_link_is_https(self):
		host_name = self._expected_host()
		link, _expiry = generate_login_link(self.user_email)
		self.assertTrue(
			link.startswith(host_name), f"LOGIN link did not start with {host_name}: {link.split('?')[0]}..."
		)

	def test_login_link_with_redirect_is_https(self):
		host_name = self._expected_host()
		link, _expiry = generate_login_link(self.user_email, redirect_to="/my-estate/pay")
		self.assertTrue(
			link.startswith(host_name), f"PAY link did not start with {host_name}: {link.split('?')[0]}..."
		)
		self.assertIn("&redirect-to=/my-estate/pay", link)

	def test_reset_link_is_https(self):
		host_name = self._expected_host()
		link = generate_reset_link(self.user_email)
		self.assertTrue(
			link.startswith(host_name), f"RESET link did not start with {host_name}: {link.split('?')[0]}..."
		)

	def test_pay_now_link_is_https(self):
		host_name = self._expected_host()
		from estate_ops.utils.estate_test_fixtures import make_customer

		link = _pay_now_link(self.contact.name, make_customer("Auth Link Customer").name)
		self.assertIsNotNone(link)
		self.assertTrue(
			link.startswith(host_name), f"BALANCE/PAY link did not start with {host_name}: {link.split('?')[0]}..."
		)
