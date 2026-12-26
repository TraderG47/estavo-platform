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
			with patch.object(branding, "_role_of", return_value=None):
				branding.apply_sender_name(doc)
			self.assertEqual(doc.sender, "Palm Grove via ESTAVO <noreply@example.com>")
			doc = frappe._dict(sender="Ada Obi <noreply@example.com>")
			with patch.object(branding, "_role_of", return_value=None):
				branding.apply_sender_name(doc)
			self.assertEqual(doc.sender, "Ada Obi <noreply@example.com>")

	def test_platform_mail_shows_its_role_and_resident_mail_replies_to_the_office(self):
		frappe.db.set_value("Estate Settings", COMPANY, {"email_sender_name": "Palm Grove", "office_email": "office@palmgrove.example"})
		msg = "From: ESTAVO Noreply <noreply@example.com>\r\nTo: <!--recipient-->\r\nReply-To: noreply@example.com\r\nSubject: x\r\n\r\nbody"
		with patch.object(branding, "estate_company", return_value=COMPANY):
			for role, address, shown, reply in (
				("alerts", "alerts@example.com", "ESTAVO Alerts", "noreply@example.com"),
				("billing", "billing@example.com", "Flexsource Billing", "noreply@example.com"),
				("noreply", "noreply@example.com", "Palm Grove via ESTAVO", "office@palmgrove.example"),
			):
				doc = frappe._dict(sender=f"Notification <{address}>", message=msg)
				with patch.object(branding, "_role_of", return_value=role):
					branding.apply_sender_name(doc)
				self.assertEqual(doc.sender, f"{shown} <{address}>")
				self.assertIn(f"From: {shown} <{address}>\r\n", doc.message)
				self.assertIn(f"Reply-To: {reply}\r\n", doc.message)
				self.assertTrue(doc.message.endswith("\r\n\r\nbody"))

	def test_a_reply_never_goes_to_noreply_and_a_missing_office_falls_back_to_support(self):
		frappe.db.set_value("Estate Settings", COMPANY, "office_email", "")
		with patch.object(branding, "estate_company", return_value=COMPANY), patch.dict(frappe.conf, {"estavo_support_email": ""}):
			doc = frappe._dict(sender="Notification <noreply@example.com>", message="From: x <noreply@example.com>\r\nReply-To: noreply@example.com\r\n\r\nb")
			with patch.object(branding, "_role_of", return_value="noreply"):
				branding.apply_sender_name(doc)
		self.assertIn(f"Reply-To: {branding.SUPPORT_PLACEHOLDER}\r\n", doc.message)
		self.assertNotIn("Reply-To: noreply", doc.message)

	def test_no_sent_via_erpnext_footer(self):
		frappe.db.set_single_value("System Settings", "disable_standard_email_footer", 0)
		frappe.db.set_default("disable_standard_email_footer", 0)
		branding.ensure_mail_defaults()
		self.assertEqual(frappe.db.get_single_value("System Settings", "disable_standard_email_footer"), 1)
		self.assertEqual(str(frappe.db.get_default("disable_standard_email_footer")), "1")

	def test_the_site_scan_finds_a_forked_name_in_settings(self):
		self.assertNotIn(f"Estate Settings {COMPANY}: estate_display_name", branding.scan_site())
		frappe.db.set_value("Estate Settings", COMPANY, "estate_display_name", "Willc" + "rown Court")
		self.assertIn(f"Estate Settings {COMPANY}: estate_display_name", branding.scan_site())


class TestNoPoweredByFooter(IntegrationTestCase):
	def test_the_footer_names_neither_erpnext_nor_frappe(self):
		html = frappe.render_template("templates/includes/footer/footer_powered.html", {})
		self.assertNotIn("ERPNext", html)
		self.assertNotIn("Frappe", html)


class TestFlexsourceOnlySettings(IntegrationTestCase):
	def test_notification_gate_and_meta_fields_are_flexsource_only(self):
		meta = frappe.get_meta("Estate Settings")
		for name in ("notifications_enabled", "whatsapp_sender_number", "whatsapp_phone_number_id", "wa_template_invoice_issued",
		             "owner_escalation_template"):
			self.assertEqual(meta.get_field(name).permlevel, 2, name)
		self.assertEqual(meta.get_field("announcement_requires_approval").permlevel, 0)  # the Estate Administrator's
		self.assertNotIn("System Manager", [f.label or "" for f in meta.fields if f.fieldtype == "Section Break"][1])

	def test_billing_the_email_domain_and_the_template_set_are_flexsource_only_too(self):
		meta = frappe.get_meta("Estate Settings")
		for name in ("billing_enabled", "resident_email_domain", "wa_template_set", "access_code_income_treatment", "access_code_liability_account"):
			self.assertEqual(meta.get_field(name).permlevel, 2, name)

	def test_no_field_is_in_a_section_the_reader_cannot_see(self):
		"""The form lays fields out in `field_order`: a field a person may read must not sit in a section whose break needs a higher level."""
		meta = frappe.get_meta("Estate Settings")
		section = None
		for f in meta.fields:
			if f.fieldtype in ("Section Break", "Tab Break"):
				section = f
			elif section is not None:
				self.assertLessEqual(int(section.permlevel or 0), int(f.permlevel or 0), f"{f.fieldname} sits in {section.fieldname}")

	def test_the_transfer_window_label_text_and_code_agree(self):
		meta = frappe.get_meta("Estate Settings")
		f = meta.get_field("transfer_session_minutes")
		self.assertIn("15 to 480", f.label)
		self.assertIn("15 to 480", f.description)

	def test_switching_billing_is_logged_like_the_notifications_gate(self):
		from estate_ops.utils.estate_test_fixtures import make_company

		company = make_company("Billing Gate Log Estate")
		doc = frappe.get_doc("Estate Settings", company) if frappe.db.exists("Estate Settings", company) else frappe.get_doc(
			{"doctype": "Estate Settings", "company": company}).insert(ignore_permissions=True)
		doc.reload()
		before = frappe.db.count("Master Action Log", {"action": "Monthly billing switched on"})
		doc.billing_enabled = 1
		doc.save(ignore_permissions=True)
		self.assertEqual(frappe.db.count("Master Action Log", {"action": "Monthly billing switched on"}), before + 1)

	def test_switching_the_gate_is_logged(self):
		from estate_ops.utils.estate_test_fixtures import make_company

		company = make_company("Gate Log Estate")
		before = frappe.db.count("Master Action Log")
		doc = frappe.get_doc("Estate Settings", company) if frappe.db.exists("Estate Settings", company) else frappe.get_doc(
			{"doctype": "Estate Settings", "company": company}).insert(ignore_permissions=True)
		doc.reload()
		doc.notifications_enabled = 1
		doc.save(ignore_permissions=True)
		self.assertEqual(frappe.db.count("Master Action Log"), before + 1)
		doc.reload()
		doc.notifications_enabled = 1
		doc.save(ignore_permissions=True)
		self.assertEqual(frappe.db.count("Master Action Log"), before + 1)  # no change, no entry


class TestLawmaStartsOffForNewEstates(IntegrationTestCase):
	"""26 Dec: a newly provisioned estate starts with LAWMA off (Flexsource switches it on per client); every existing estate keeps its setting."""

	def test_a_new_estate_starts_with_lawma_off(self):
		from estate_ops.estate_ops.doctype.estate_settings.estate_settings import NEW_ESTATE_VALUES, lawma_enabled

		self.assertEqual(NEW_ESTATE_VALUES, {"lawma_enabled": 0})
		company = make_company("Lawma Off Estate")
		frappe.get_doc({"doctype": "Estate Settings", "company": company, **NEW_ESTATE_VALUES}).insert(ignore_permissions=True)
		self.assertFalse(lawma_enabled(company))

	def test_an_existing_estate_keeps_the_default_on(self):
		from estate_ops.estate_ops.doctype.estate_settings.estate_settings import lawma_enabled

		company = make_company("Lawma Existing Estate")
		frappe.get_doc({"doctype": "Estate Settings", "company": company}).insert(ignore_permissions=True)  # as before the change
		self.assertTrue(lawma_enabled(company))
