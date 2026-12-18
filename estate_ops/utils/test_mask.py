"""The masking script (copies of live data only)."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops.utils import mask as mod
from estate_ops.utils.estate_test_fixtures import make_contact


class TestMask(IntegrationTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_the_same_original_always_gets_the_same_dummy_in_every_format(self):
		m = mod.Masker()
		local = m.value("mobile_no", "08031234567")
		self.assertRegex(local, r"^00\d{9}$")
		for column, value, expected in (
			("mobile_no", "2348031234567", "234" + local[1:]),
			("phone", "+234 803 123 4567", "+234" + local[1:]),
			("whatsapp_optin_number", "8031234567", local[1:]),
			("content", "Call 0803 123 4567 today", f"Call {local} today"),
			("content", "from +2348031234567.", f"from +234{local[1:]}."),
		):
			self.assertEqual(m.value(column, value), expected, value)
		self.assertNotEqual(m.value("phone", "08059999999"), local)
		self.assertEqual(m.value("phone", local), local)  # running it again changes nothing
		self.assertEqual(mod.Masker().value("mobile_no", "08031234567"), local)  # a second run gives the same dummy

	def test_emails_and_what_is_left_alone(self):
		m = mod.Masker()
		masked = m.value("content", "Ada.Obi@gmail.com wrote")
		self.assertRegex(masked, r"^u[0-9a-f]{14}@masked\.invalid wrote$")
		self.assertEqual(m.value("email", "ada.obi@gmail.com"), masked.split()[0])
		for text in ("payment.gateway@estavo.invalid", "whatsapp.service@estavo.invalid", "resident.link@estavo.invalid", "x@residents.invalid", "admin@example.com", "TST-AB12-20261213120000-abcde", "INV-2026-0803123456789", "N12,500,000.00"):
			self.assertEqual(m.value("content", text), text, text)

	def test_it_rewrites_the_database_and_keeps_links_together(self):
		contact = make_contact("Masky", "08031112223")
		log = frappe.get_doc({"doctype": "WhatsApp Message Log", "message_id": frappe.generate_hash(length=12), "phone_number": "2348031112223", "message_body": "mail me at masky.person@gmail.com"}).insert(ignore_permissions=True)
		mod.mask(tables=("tabContact", "tabContact Phone", "tabWhatsApp Message Log"), commit=False)
		number = frappe.db.get_value("Contact", contact.name, "mobile_no")
		self.assertRegex(number, r"^00\d{9}$")
		stored = frappe.db.get_value("WhatsApp Message Log", log.name, ["phone_number", "message_body"])
		self.assertEqual(stored[0], "234" + number[1:])
		self.assertNotIn("gmail", stored[1])

	def test_it_refuses_the_live_site_and_unmarked_copies(self):
		for site, conf, confirm in (
			("portal.example-estate.com.ng", {}, "portal.example-estate.com.ng"),
			("copy.estate.test", {}, "copy.estate.test"),
			("test-estate.local", {}, "something-else"),
		):
			with patch.object(frappe.local, "site", site), patch.object(frappe.local, "conf", frappe._dict(conf)), patch.object(mod, "mask") as inner:
				self.assertRaises(frappe.ValidationError, mod.run, confirm)
			inner.assert_not_called()
