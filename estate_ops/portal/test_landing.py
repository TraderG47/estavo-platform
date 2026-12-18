"""Login landing page per role: staff -> /desk, guard-only -> /gate, resident -> /my-estate."""

import frappe
from frappe.tests import IntegrationTestCase
from frappe.website.utils import get_home_page


class TestLoginLanding(IntegrationTestCase):
	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def _landing(self, *roles, user_type="System User"):
		email = f"landing.{frappe.generate_hash(length=8)}@landing-test.example"
		frappe.get_doc(
			{
				"doctype": "User", "email": email, "first_name": "Landing", "send_welcome_email": 0,
				"user_type": user_type, "roles": [{"role": r} for r in roles],
			}
		).insert(ignore_permissions=True)
		frappe.cache.hdel("home_page", email)
		frappe.set_user(email)
		try:
			return get_home_page()
		finally:
			frappe.set_user("Administrator")

	# Staff land inside the desk, on their own workspace (portal/workspaces.py sets it from their roles).
	DESK = {
		"System Manager": "/desk/kingsbay-estate", "Estate Administrator": "/desk/kingsbay-estate",
		"Estate Office": "/desk/estate-office", "Finance Office": "/desk/estate-accountant",
	}

	def test_every_staff_role_lands_on_desk(self):
		for role, page in self.DESK.items():
			with self.subTest(role=role):
				self.assertEqual(self._landing(role), page)

	def test_only_security_gate_lands_on_gate(self):
		self.assertEqual(self._landing("Security Gate", user_type="Website User"), "gate")

	def test_site_owner_with_every_estate_role_including_security_gate_lands_on_desk(self):
		# The Customer (resident) role lives on a separate resident login (spec 7a).
		everything = ("System Manager", "Estate Administrator", "Estate Office", "Finance Office", "Security Gate")
		self.assertEqual(self._landing(*everything), "/desk/kingsbay-estate")

	def test_security_gate_plus_any_staff_role_lands_on_desk(self):
		for role, page in self.DESK.items():
			with self.subTest(role=role):
				self.assertEqual(self._landing("Security Gate", role), page)

	def test_resident_lands_on_my_estate(self):
		self.assertEqual(self._landing("Customer", user_type="Website User"), "my-estate")

	def test_no_role_or_user_level_override_remains(self):
		self.assertEqual(frappe.get_all("Role", filters={"home_page": ["not in", ["", None]]}, pluck="name"), [])
		self.assertFalse(frappe.db.get_single_value("Portal Settings", "default_portal_home"))
		self.assertFalse(frappe.db.get_single_value("Website Settings", "home_page"))
		self.assertFalse(frappe.get_hooks("role_home_page"))
		self.assertEqual(frappe.get_hooks("get_website_user_home_page"), ["estate_ops.portal.landing.get_home_page"])
