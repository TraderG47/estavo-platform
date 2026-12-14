"""Portal login for real: an actual WSGI request cycle (login -> /my-estate), not
just the redirect calculation. Regression for release 05h: the Primary Resident was
shown "Portal access is available to the primary resident and the deputy only."

These tests COMMIT (a real request can only see committed data), so every object
uses unique names."""

import re

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils.password import update_password
from werkzeug.test import Client
from werkzeug.wrappers import Response

from estate_ops.access.test_occupancy_model import OccupancyBase, send


class Browser:
	"""A cookie-keeping client running the real Frappe WSGI app in-process."""

	def __init__(self, site):
		from frappe.app import application

		self.site = site
		self.client = Client(application, Response)

	def request(self, method, path, **kwargs):
		site = self.site
		try:
			frappe.db.commit()
			response = self.client.open(path, method=method, headers={"X-Frappe-Site-Name": site}, **kwargs)
			body = response.get_data(as_text=True)
			return response, body
		finally:
			# the app tears down frappe.local after each request: bring the test's context back
			frappe.init(site=site)
			frappe.connect()
			frappe.set_user("Administrator")

	def login(self, user, password):
		return self.request("POST", "/api/method/login", data={"usr": user, "pwd": password})


class TestPortalLoginForReal(OccupancyBase):
	def setUp(self):
		super().setUp()
		self.site = frappe.local.site
		self.password = "Portal-Test-" + frappe.generate_hash(length=10)

	def _portal_user(self, contact, roles=("Customer",)):
		email = self._user(*roles, user_type="Website User")
		frappe.db.set_value("Contact", {"user": email}, "user", None)  # User.insert made its own Contact
		frappe.db.set_value("Contact", contact.name, "user", email)
		update_password(email, self.password)
		return email

	def _assert_reaches_my_estate(self, browser, email):
		response, body = browser.login(email, self.password)
		self.assertEqual(response.status_code, 200, body[:300])
		self.assertRegex(frappe.parse_json(body)["home_page"], r"my-estate$")
		page, html = browser.request("GET", "/my-estate")
		self.assertEqual(page.status_code, 200, html[:300])
		self.assertNotIn("Portal access is available to the primary resident and the deputy only", html)
		self.assertIn(self.customer.customer_name, html)  # their own account, not someone else's
		return html

	def test_primary_resident_logs_in_and_reaches_my_estate(self):
		email = self._portal_user(self.rita)
		self._assert_reaches_my_estate(Browser(self.site), email)

	def test_primary_resident_still_reaches_it_when_household_contacts_share_the_user(self):
		"""The 05h bug: Household members' Contacts pointed at the same Website User
		and the portal resolved the user to one of THEM."""
		email = self._portal_user(self.rita)
		for member in (self.ada, self.sam):
			frappe.db.set_value("Contact", member.name, "user", email)
		self.assertGreater(frappe.db.count("Contact", {"user": email}), 1)
		self._assert_reaches_my_estate(Browser(self.site), email)

	def test_shared_user_with_the_primary_contact_created_last_still_works(self):
		email = self._portal_user(self.ada)  # a member's Contact is the first one found
		frappe.db.set_value("Contact", self.rita.name, "user", email)
		self._assert_reaches_my_estate(Browser(self.site), email)

	def test_a_household_member_alone_is_refused_with_the_message(self):
		email = self._portal_user(self.ada)
		browser = Browser(self.site)
		self.assertEqual(browser.login(email, self.password)[0].status_code, 200)
		page, html = browser.request("GET", "/my-estate")
		self.assertEqual(page.status_code, 403)
		self.assertIn("Portal access is available to the primary resident and the deputy only", html)

	def test_login_link_from_whatsapp_logs_the_primary_resident_into_the_portal(self):
		email = self._portal_user(self.rita)
		reply = send(self.rita, self.customer, "LOGIN")
		link = re.search(r"https?://\S+", reply).group(0)
		path = link.split("//", 1)[1].split("/", 1)[1]
		browser = Browser(self.site)
		self.assertTrue(path.startswith("l/"), path)  # the short link
		response, _ = browser.request("GET", "/" + path)
		self.assertEqual(response.status_code, 302)
		target = response.headers["Location"].split("//", 1)[1].split("/", 1)[1]
		self.assertIn("login_via_key", target)
		response, _ = browser.request("GET", "/" + target)
		self.assertIn(response.status_code, (200, 302), response.status_code)
		page, html = browser.request("GET", "/my-estate")
		self.assertEqual(page.status_code, 200, html[:300])
		self.assertIn(self.customer.customer_name, html)

	def test_login_and_reset_on_whatsapp_follow_the_same_rule(self):
		self._portal_user(self.rita)
		self.assertIn("Tap to log in", send(self.rita, self.customer, "LOGIN"))
		self.assertIn("password here", send(self.rita, self.customer, "RESET"))
		for member in (self.ada, self.sam):
			for word in ("LOGIN", "RESET"):
				self.assertEqual(send(member, self.customer, word), "Portal access is available to the primary resident and the deputy only.", word)

	def test_portal_check_is_the_same_definition_the_whatsapp_menus_use(self):
		from estate_ops.portal.context import is_primary_occupant
		from estate_ops.whatsapp import audience as aud

		for contact, expect in ((self.rita, True), (self.ada, False), (self.sam, False)):
			self.assertEqual(is_primary_occupant(contact.name, self.customer.name), expect)
			self.assertEqual(aud.audience_for(contact.name, self.customer.name) == aud.PRIMARY, expect)

	def test_an_ended_primary_occupancy_does_not_count(self):
		email = self._portal_user(self.rita)
		unit = frappe.get_doc("Unit", self.unit.name)
		unit.occupants[0].active_to = frappe.utils.add_days(frappe.utils.today(), -1)
		unit.save(ignore_permissions=True)
		browser = Browser(self.site)
		browser.login(email, self.password)
		page, _html = browser.request("GET", "/my-estate")
		self.assertEqual(page.status_code, 403)

	def test_patch_unlinks_members_from_a_shared_portal_user(self):
		from estate_ops.patches import unlink_member_portal_users

		email = self._portal_user(self.rita)
		for member in (self.ada, self.sam):
			frappe.db.set_value("Contact", member.name, "user", email)
		unlink_member_portal_users.execute()
		self.assertEqual(frappe.db.get_value("Contact", self.rita.name, "user"), email)
		self.assertFalse(frappe.db.get_value("Contact", self.ada.name, "user"))
		self.assertFalse(frappe.db.get_value("Contact", self.sam.name, "user"))
		self.assertEqual(frappe.db.get_value("User", email, "enabled"), 1)  # the primary's login stays on
