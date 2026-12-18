"""Phase 4 (spec section 7): who the estate is comes only from its own site."""

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops import branding
from estate_ops.utils.estate_test_fixtures import make_company

COMPANY = "Branding Test Estate"


class TestBranding(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		make_company(COMPANY)
		if not frappe.db.exists("Estate Settings", COMPANY):
			frappe.get_doc({"doctype": "Estate Settings", "company": COMPANY}).insert(ignore_permissions=True)
		for field in branding.FIELDS:
			frappe.db.set_value("Estate Settings", COMPANY, field, None)

	def tearDown(self):
		frappe.db.rollback()

	def test_a_new_estate_shows_its_own_name_with_neutral_defaults(self):
		s = branding.settings(COMPANY)
		self.assertEqual((s.estate_name, s.portal_title, s.sender_name, s.email_footer), (COMPANY,) * 4)
		self.assertEqual(s.colour, branding.DEFAULT_COLOUR)
		self.assertEqual(s.login_text, f"Sign in to {COMPANY}")

	def test_the_estate_sets_its_own_name_and_branding(self):
		frappe.db.set_value("Estate Settings", COMPANY, {"estate_display_name": "Palm Grove", "brand_color": "#123456",
			"portal_title": "Palm Grove Residents", "office_email": "office@palmgrove.example"})
		s = branding.settings(COMPANY)
		self.assertEqual((s.estate_name, s.colour, s.portal_title), ("Palm Grove", "#123456", "Palm Grove Residents"))
		self.assertEqual(branding.office_email(COMPANY), "office@palmgrove.example")

	def test_links_are_built_from_the_sites_own_url(self):
		with patch.dict(frappe.local.conf, {"host_name": "https://estate.example"}):
			self.assertEqual(branding.portal_url("/my-estate"), "https://estate.example/my-estate")

	def test_service_users_are_the_same_on_every_site(self):
		from estate_ops.payments import service_user
		from estate_ops.utils import system_user

		for address in (service_user.USER, system_user.WHATSAPP, system_user.LINK):
			self.assertTrue(address.endswith("@" + branding.SERVICE_DOMAIN), address)

	def test_the_manifest_is_per_site(self):
		frappe.db.set_value("Estate Settings", COMPANY, {"estate_display_name": "Palm Grove", "brand_color": "#123456"})
		with patch.object(branding, "estate_company", return_value=COMPANY):
			branding.manifest("gate")
		body = json.loads(frappe.response["filecontent"])
		self.assertEqual((body["name"], body["start_url"], body["theme_color"]), ("Palm Grove Gate", "/gate", "#123456"))
		self.assertTrue(all(i["src"].startswith("/assets/estate_ops/") for i in body["icons"]))

	def test_saving_estate_settings_renames_the_site(self):
		frappe.db.set_value("Estate Settings", COMPANY, {"estate_display_name": "Palm Grove", "email_footer": "Palm Grove Estate Office"})
		with patch.object(branding, "estate_company", side_effect=lambda company=None: COMPANY):
			branding.sync_site(frappe.get_doc("Estate Settings", COMPANY))
		self.assertEqual(frappe.db.get_single_value("Website Settings", "app_name"), "Palm Grove")
		self.assertEqual(frappe.db.get_default("email_footer_address"), "Palm Grove Estate Office")

	def test_system_mail_goes_out_under_the_estates_name_and_a_persons_name_is_kept(self):
		frappe.db.set_value("Estate Settings", COMPANY, "email_sender_name", "Palm Grove")
		with patch.object(branding, "estate_company", return_value=COMPANY):
			doc = frappe._dict(sender="Notification <noreply@example.com>")
			branding.apply_sender_name(doc)
			self.assertEqual(doc.sender, "Palm Grove <noreply@example.com>")
			doc = frappe._dict(sender="Ada Obi <noreply@example.com>")
			branding.apply_sender_name(doc)
			self.assertEqual(doc.sender, "Ada Obi <noreply@example.com>")

	def test_the_site_scan_finds_a_forked_name_in_settings(self):
		self.assertNotIn(f"Estate Settings {COMPANY}: estate_display_name", branding.scan_site())
		frappe.db.set_value("Estate Settings", COMPANY, "estate_display_name", "Willc" + "rown Court")
		self.assertIn(f"Estate Settings {COMPANY}: estate_display_name", branding.scan_site())
