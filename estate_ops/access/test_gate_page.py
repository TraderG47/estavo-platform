"""The /gate page as it is served (browser addendum §2, §3.5)."""

import secrets

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import set_request
from frappe.website.serve import get_response_content

from estate_ops.utils.estate_test_fixtures import make_company, set_estate_setting


class TestGatePage(IntegrationTestCase):
	def setUp(self):
		self.company = make_company()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def render(self, user):
		request = getattr(frappe.local, "request", None)
		frappe.set_user(user)
		try:
			set_request(method="GET", path="/gate")
			frappe.local.form_dict = frappe._dict()
			return get_response_content("gate")
		finally:
			frappe.local.request = request
			frappe.set_user("Administrator")

	def switches(self, keys, qr):
		set_estate_setting(self, self.company, guard_key_login_enabled=keys, send_code_qr_on_whatsapp=qr)

	def staff(self):
		email = f"gate.{secrets.token_hex(5)}@gate-test.example"
		frappe.get_doc({"doctype": "User", "email": email, "first_name": "Ada", "last_name": "Obi", "send_welcome_email": 0,
			"roles": [{"role": "Estate Administrator"}]}).insert(ignore_permissions=True)
		return email

	def test_logged_out_gets_the_key_dialog_only_while_key_login_is_on(self):
		self.switches(1, 0)
		html = self.render("Guest")
		for text in ("Enter your gate key", "Staff sign in", "/assets/estate_ops/js/gate_scanner.js"):
			self.assertIn(text, html)
		self.assertNotIn('id="code"', html)
		self.switches(0, 0)
		self.assertNotIn("Enter your gate key", self.render("Guest"))

	def test_staff_banner_and_the_qr_switch(self):
		self.switches(0, 0)
		staff = self.staff()
		html = self.render(staff)
		self.assertIn("Signed in as staff: Ada Obi", html)
		self.assertNotIn('id="scan-code"', html)
		self.assertNotIn("Hand over</button>", html)
		self.assertNotIn("Enter your gate key", html)
		self.switches(1, 1)
		html = self.render(staff)
		self.assertIn('id="scan-code"', html)
		self.assertIn("Hand over</button>", html)
		self.assertNotIn('id="end-shift"', html)
