"""The desk splash image is the ESTAVO logo, filled in by migrate only when empty and only when the file is on the site."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops.portal import brand


class TestSplashImage(IntegrationTestCase):
	def setUp(self):
		self.before = frappe.db.get_single_value("Website Settings", "splash_image")
		self.made = []
		logo = frappe.get_doc({"doctype": "File", "file_name": f"splash-test-{frappe.generate_hash(length=6)}.png", "content": b"png", "is_private": 0}).insert(ignore_permissions=True)
		self.made.append(logo.name)
		patcher = patch.object(brand, "LOGO", logo.file_url)  # stands for /files/estavo-logo-login.png, which is on production
		patcher.start()
		self.addCleanup(patcher.stop)

	def tearDown(self):
		for name in self.made:
			frappe.delete_doc("File", name, force=True, ignore_permissions=True)
		frappe.db.set_single_value("Website Settings", "splash_image", self.before)

	def test_an_empty_splash_image_becomes_the_logo(self):
		frappe.db.set_single_value("Website Settings", "splash_image", "")
		self.assertTrue(brand.set_splash_image())
		self.assertEqual(frappe.db.get_single_value("Website Settings", "splash_image"), brand.LOGO)

	def test_a_splash_image_chosen_on_the_desk_is_kept(self):
		frappe.db.set_single_value("Website Settings", "splash_image", "/files/something-else.png")
		self.assertFalse(brand.set_splash_image())
		self.assertEqual(frappe.db.get_single_value("Website Settings", "splash_image"), "/files/something-else.png")

	def test_nothing_is_set_when_the_logo_file_is_not_on_the_site(self):
		for name in self.made:
			frappe.delete_doc("File", name, force=True, ignore_permissions=True)
		self.made = []
		frappe.db.set_single_value("Website Settings", "splash_image", "")
		self.assertFalse(brand.set_splash_image())
		self.assertFalse(frappe.db.get_single_value("Website Settings", "splash_image"))
