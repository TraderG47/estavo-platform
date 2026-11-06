"""Template-or-email notifications (whatsapp/notify.py)."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops.utils.estate_test_fixtures import add_occupant, make_company, make_contact, make_customer, make_unit, set_estate_setting, unique_phone
from estate_ops.whatsapp import notify


class TestNotify(IntegrationTestCase):
	def setUp(self):
		self.company = make_company()
		self.unit = make_unit(self.company)
		self.customer = make_customer("Notify Household")
		self.contact = make_contact("Ada", unique_phone())
		self._set_email(f"ada.{frappe.generate_hash(length=5)}@example.com")
		self.ref = f"INV-{frappe.generate_hash(length=8)}"
		add_occupant(self.unit, self.contact, self.customer, role="Primary Resident", is_primary=1)

	def _set_email(self, email):
		contact = frappe.get_doc("Contact", self.contact.name)
		contact.email_ids = []
		contact.append("email_ids", {"email_id": email, "is_primary": 1})
		contact.save(ignore_permissions=True)

	def _send(self, **kw):
		return notify.send("invoice_issued", self.company, self.contact.name, ["INV-1", "N5,000.00", "30 Nov 2026"],
			subject="s", email_body="<p>b</p>", reference=("Sales Invoice", self.ref), **kw)

	def test_falls_back_to_email_until_a_template_name_is_set(self):
		with patch.object(frappe, "sendmail") as mail, patch("estate_ops.whatsapp.notify.client.send_template_message") as tmpl:
			self.assertEqual(self._send(), "email")
		mail.assert_called_once()
		tmpl.assert_not_called()

	def test_uses_the_named_template_once_configured(self):
		set_estate_setting(self, self.company, wa_template_invoice_issued="kingsbay_invoice_issued")
		with patch.object(frappe, "sendmail") as mail, patch("estate_ops.whatsapp.notify.client.send_template_message") as tmpl:
			self.assertEqual(self._send(), "whatsapp")
		mail.assert_not_called()
		self.assertEqual(tmpl.call_args.args[1:], ("kingsbay_invoice_issued", ["INV-1", "N5,000.00", "30 Nov 2026"]))

	def test_whatsapp_failure_falls_back_to_email(self):
		set_estate_setting(self, self.company, wa_template_invoice_issued="kingsbay_invoice_issued")
		with patch.object(frappe, "sendmail") as mail, patch("estate_ops.whatsapp.notify.client.send_template_message", side_effect=RuntimeError("boom")):
			self.assertEqual(self._send(), "email")
		mail.assert_called_once()

	def test_placeholder_email_is_never_mailed(self):
		self._set_email("x@residents.invalid")
		with patch.object(frappe, "sendmail") as mail:
			self.assertEqual(self._send(), "skipped")
		mail.assert_not_called()

	def test_dedupe_window(self):
		with patch.object(frappe, "sendmail"):
			self.assertEqual(self._send(dedupe_days=7), "email")
			self.assertEqual(self._send(dedupe_days=7), "duplicate")

	def test_button_suffix_is_passed(self):
		set_estate_setting(self, self.company, wa_template_payment_receipt="kingsbay_payment_receipt")
		with patch("estate_ops.whatsapp.notify.client.send_template_message") as tmpl:
			notify.send("payment_receipt", self.company, self.contact.name, ["N1", "d", "r"], button_params=["ACC-PAY-1"])
		self.assertEqual(tmpl.call_args.kwargs["button_params"], ["ACC-PAY-1"])

	def test_variables_are_single_line(self):
		self.assertEqual(notify.clean("a\n\n  b\tc"), "a b c")

	def test_customer_recipient_is_the_primary_resident(self):
		self.assertEqual(notify.customer_recipient(self.customer.name), (self.contact.name, self.company))

	def test_household_invite_needs_a_template(self):
		self.assertFalse(notify.send_household_invite(self.company, self.contact.name, "Ada", self.unit.name))
