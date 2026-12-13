"""The number owner always messages first: Onboard Resident and a Contact's mobile-number change
send nothing; a number change removes the verified mark and the opt-in.
No test calls Meta or WhatsApp."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops.portal import onboarding
from estate_ops.utils.estate_test_fixtures import add_occupant, make_company, make_contact, make_customer, make_unit, set_estate_setting, unique_phone
from estate_ops.whatsapp import client, contacts, optin, verification

COMPANY = "Number Events Test Co"


class TestNumberEvents(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_company(COMPANY)
		frappe.db.commit()

	def setUp(self):
		self.phone = unique_phone()
		self.new_phone = unique_phone()
		self.contact = make_contact("Jumoke", self.phone)
		self.customer = make_customer(f"Events {frappe.generate_hash(length=5)}")
		self.unit = make_unit(COMPANY, unit_type="Standalone", building_type="Standalone")
		set_estate_setting(self, COMPANY, notifications_enabled=0, wa_template_verification_prompt="kingsbay_number_confirmation")
		patcher = patch.object(frappe.db, "commit")
		patcher.start()
		self.addCleanup(patcher.stop)
		self.send = patch.object(client, "send_template_message")
		self.interactive = patch.object(client, "send_interactive_buttons")
		self.template = self.send.start()
		self.buttons = self.interactive.start()
		self.addCleanup(self.send.stop)
		self.addCleanup(self.interactive.stop)

	def tearDown(self):
		frappe.db.rollback()

	def sent(self):
		return self.template.call_count + self.buttons.call_count

	def occupant(self, contact=None):
		return frappe.db.get_value("Unit Occupant", {"contact": (contact or self.contact).name}, ["name", "whatsapp_verified", "verification_prompt_count", "verification_prompt_sent_on"], as_dict=True)

	def change_number(self, phone, contact=None):
		contact = contact or self.contact
		contact.reload()
		contact.phone_nos = []
		contact.append("phone_nos", {"phone": phone, "is_primary_mobile_no": 1})
		contact.save(ignore_permissions=True)

	def test_a_verified_persons_number_change_leaves_them_unverified_and_sends_nothing(self):
		add_occupant(self.unit, self.contact, self.customer, whatsapp_verified=1)
		self.assertTrue(optin.is_opted_in(self.contact.name))
		self.change_number(self.new_phone)
		row = self.occupant()
		self.assertEqual((row.whatsapp_verified, row.verification_prompt_count), (0, 0))
		self.assertFalse(optin.is_opted_in(self.contact.name))
		self.assertFalse(optin.has_messaged(self.contact.name))
		self.assertEqual(self.sent(), 0)

	def test_the_old_number_can_no_longer_use_commands(self):
		add_occupant(self.unit, self.contact, self.customer, whatsapp_verified=1)
		self.assertIsNotNone(contacts.resolve_active_occupant_row(self.phone))
		self.change_number(self.new_phone)
		self.assertIsNone(contacts.resolve_active_occupant_row(self.phone))
		new_row = contacts.resolve_active_occupant_row(self.new_phone)
		self.assertIsNotNone(new_row)
		self.assertFalse(new_row.get("whatsapp_verified"))  # the new number must confirm first

	def test_changing_back_to_the_old_number_does_not_opt_it_in_again(self):
		add_occupant(self.unit, self.contact, self.customer, whatsapp_verified=1)
		self.change_number(self.new_phone)
		self.change_number(self.phone)
		self.assertFalse(optin.is_opted_in(self.contact.name))

	def test_a_pending_prompt_for_the_old_number_is_ended(self):
		add_occupant(self.unit, self.contact, self.customer, whatsapp_verified=0)
		name = self.occupant().name
		frappe.db.set_value("Unit Occupant", name, {"verification_prompt_count": 3, "verification_alert_sent": 1, "verification_prompt_sent_on": frappe.utils.now_datetime()})
		frappe.db.set_value("Contact", self.contact.name, {"verification_denied_on": frappe.utils.now_datetime(), "verification_denied_number": self.phone, "verification_block_reason": "Replied NO"})
		self.change_number(self.new_phone)
		self.assertEqual(frappe.db.get_value("Unit Occupant", name, ["verification_prompt_count", "verification_alert_sent"]), (0, 0))
		self.assertFalse(frappe.db.get_value("Contact", self.contact.name, "verification_denied_on"))
		self.assertEqual(self.sent(), 0)

	def test_onboard_resident_sends_nothing(self):
		set_estate_setting(self, COMPANY, notifications_enabled=1)
		result = onboarding.onboard_resident(self.unit.name, "Ngozi", "Eze", self.new_phone, "Primary Resident")
		self.assertEqual(self.sent(), 0)
		row = self.occupant(frappe._dict(name=result["contact"]))
		self.assertEqual((row.whatsapp_verified, row.verification_prompt_count), (0, 0))

	def test_a_same_number_save_sends_nothing(self):
		add_occupant(self.unit, self.contact, self.customer, whatsapp_verified=1)
		self.contact.reload()
		self.contact.last_name = "Adeyemo"
		self.contact.save(ignore_permissions=True)
		self.change_number("+234" + self.phone[1:])  # the same number written differently
		self.assertEqual(self.sent(), 0)
		self.assertEqual(self.occupant().whatsapp_verified, 1)

	def test_a_plain_contact_insert_sends_nothing(self):
		make_contact("Loader", unique_phone())
		self.assertEqual(self.sent(), 0)

	def test_a_patch_migrate_or_install_edit_leaves_the_record_alone(self):
		add_occupant(self.unit, self.contact, self.customer, whatsapp_verified=1)
		for flag in ("in_patch", "in_migrate", "in_install"):
			setattr(frappe.flags, flag, True)
			try:
				self.change_number(unique_phone())
			finally:
				setattr(frappe.flags, flag, False)
		self.assertEqual(self.sent(), 0)
		self.assertEqual(self.occupant().whatsapp_verified, 1)

	def test_a_data_import_change_removes_the_verified_mark_and_sends_nothing(self):
		add_occupant(self.unit, self.contact, self.customer, whatsapp_verified=1)
		frappe.flags.in_import = True
		try:
			self.change_number(self.new_phone)
		finally:
			frappe.flags.in_import = False
		self.assertEqual(self.occupant().whatsapp_verified, 0)
		self.assertFalse(optin.is_opted_in(self.contact.name))
		self.assertEqual(self.sent(), 0)

	def test_a_number_that_said_no_stays_blocked_when_it_comes_back(self):
		add_occupant(self.unit, self.contact, self.customer, whatsapp_verified=0)
		self.change_number(self.new_phone)
		frappe.db.set_value("Contact", self.contact.name, {"verification_denied_on": frappe.utils.now_datetime(), "verification_denied_number": self.phone, "verification_block_reason": "Replied NO"})
		self.change_number(self.phone)
		self.assertTrue(verification.is_blocked(self.contact.name))
		self.assertEqual(self.sent(), 0)

	def test_a_contact_with_no_mobile_number_sends_nothing(self):
		add_occupant(self.unit, self.contact, self.customer, whatsapp_verified=1)
		self.contact.reload()
		self.contact.phone_nos = []
		self.contact.save(ignore_permissions=True)
		self.assertEqual(self.sent(), 0)

	def test_a_contact_with_no_occupancy_sends_nothing(self):
		self.change_number(self.new_phone)
		self.assertEqual(self.sent(), 0)

	def test_a_moved_out_occupancy_is_left_alone(self):
		add_occupant(self.unit, self.contact, self.customer, whatsapp_verified=1, active_to=frappe.utils.add_days(frappe.utils.today(), -1))
		self.change_number(self.new_phone)
		self.assertEqual(self.sent(), 0)
		self.assertEqual(self.occupant().whatsapp_verified, 1)
