"""No WhatsApp to a number that has not opted in (messaged the estate and confirmed with YES), except
replies to its own messages (spec §3, decision 42; FM-01 to FM-23). Nothing here calls Meta."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_months, get_first_day, today

from estate_ops.access import household
from estate_ops.billing import presuspension, reminders, suspension
from estate_ops.portal import onboarding
from estate_ops.utils.address import unit_address
from estate_ops.utils.estate_test_fixtures import add_occupant, make_company, make_contact, make_customer, make_invoice, make_unit, set_estate_setting, unique_phone
from estate_ops.whatsapp import client, notify, optin, prompts, verification, webhook

COMPANY = "Opt In Test Co"
POST = "estate_ops.whatsapp.client.requests.post"
TEMPLATES = {field: f"t_{key}" for key, field in notify.SETTING_FIELDS.items()}


class OptInBase(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_company(COMPANY)
		frappe.db.commit()

	def setUp(self):
		set_estate_setting(self, COMPANY, notifications_enabled=1, billing_enabled=1, late_after_months=1, reactivation_min_percent=100, **TEMPLATES)
		self.phone, self.owner_phone = unique_phone(), unique_phone()
		self.resident = self.contact_with_email("Rita", self.phone)
		self.customer = make_customer(f"Optin {frappe.generate_hash(length=6)}")
		self.owner = self.contact_with_email("Larry", self.owner_phone)
		self.owner_customer = make_customer(f"Owner {frappe.generate_hash(length=6)}")
		self.unit = make_unit(COMPANY, unit_type="Standalone", building_type="Standalone", owner_customer=self.owner_customer.name, owner_contact=self.owner.name)
		add_occupant(self.unit, self.resident, self.customer, role="Primary Resident", is_primary=1, whatsapp_verified=0)
		for target, kwargs in ((POST, {}), ("frappe.sendmail", {}), ("estate_ops.portal.documents.invoice_pdf_bytes", {"return_value": b"%PDF"})):
			patcher = patch(target, **kwargs)
			setattr(self, {POST: "post", "frappe.sendmail": "mail"}.get(target, "pdf"), patcher.start())
			self.addCleanup(patcher.stop)
		self.post.return_value.json.return_value = {"messages": [{"id": "wamid.X"}]}
		commit = patch.object(frappe.db, "commit")
		commit.start()
		self.addCleanup(commit.stop)
		config = patch.object(client, "_config", return_value=("tok", "123"))
		config.start()
		self.addCleanup(config.stop)

	def tearDown(self):
		frappe.db.rollback()

	def contact_with_email(self, name, phone, email=True):
		contact = make_contact(name, phone)
		if email:
			contact.reload()
			contact.append("email_ids", {"email_id": f"{name.lower()}.{frappe.generate_hash(length=6)}@example.com", "is_primary": 1})
			contact.save(ignore_permissions=True)
		return contact

	def say(self, phone, text):
		"""A message from this number through the real webhook path; returns the reply texts."""
		log = frappe.get_doc({"doctype": "WhatsApp Message Log", "message_id": f"wamid.{frappe.generate_hash(length=12)}", "phone_number": "234" + phone[1:], "message_body": text}).insert(ignore_permissions=True)
		before = self.post.call_count
		webhook._process_message(log.name)
		out = []
		for call in self.post.call_args_list[before:]:
			body = call.kwargs["json"]
			out.append(body.get("text", {}).get("body") or body.get("interactive", {}).get("body", {}).get("text") or "")
		return out

	def opt_in(self, phone):
		self.say(phone, "HELP")
		return self.say(phone, "YES")

	def whatsapps(self):
		return self.post.call_count

	def logged(self, contact):
		return frappe.db.count("Estate Notification Log", {"contact": contact.name, "detail": optin.NOT_OPTED_IN})

	def send(self, contact, key="invoice_issued", ref=None, **kw):
		kw.setdefault("email_body", "body")
		kw.setdefault("subject", "s")
		return notify.send(key, COMPANY, contact.name, ["a", "b", "c", "d"], reference=("Contact", ref or frappe.generate_hash(length=8)), **kw)

	def bill(self, amount=5000, due_date=None, customer=None):
		return make_invoice(COMPANY, customer or self.customer.name, self.unit.name, due_date or add_days(today(), -1), amount=amount)


class TestNumberOwnerMessagesFirst(OptInBase):
	def test_fm01_fm02_onboarding_sends_nothing_and_help_gets_the_prompt(self):
		phone = unique_phone()
		unit = make_unit(COMPANY, unit_type="Standalone", building_type="Standalone")
		result = onboarding.onboard_resident(unit.name, "Ngozi", "Eze", phone, "Primary Resident")
		self.assertEqual((self.whatsapps(), self.mail.call_count), (0, 0))
		reply = self.say(phone, "HELP")
		self.assertIn("Reply YES to confirm", reply[0])
		self.say(phone, "YES")
		self.assertTrue(optin.is_opted_in(result["contact"]))

	def test_fm03_fm16_a_changed_number_starts_again(self):
		self.opt_in(self.phone)
		new = unique_phone()
		doc = frappe.get_doc("Contact", self.resident.name)
		doc.phone_nos = []
		doc.append("phone_nos", {"phone": new, "is_primary_mobile_no": 1})
		before = self.whatsapps()
		doc.save(ignore_permissions=True)
		self.assertEqual(self.whatsapps(), before)
		self.assertFalse(optin.is_opted_in(self.resident.name))
		self.assertFalse(optin.has_messaged(self.resident.name))
		self.assertIn("isn't registered", self.say(self.phone, "HELP")[0])
		self.assertIn("Reply YES to confirm", self.say(new, "HELP")[0])

	def test_fm05_fm06_the_desk_status_and_unblock_send_nothing(self):
		row = lambda: frappe.get_doc("Unit", self.unit.name).occupants[0]
		self.assertEqual(row().whatsapp_status, "Waiting for the person to message the estate")
		self.say(self.phone, "HELP")
		self.say(self.phone, "NO")
		self.assertEqual(row().whatsapp_status, "Blocked")
		self.assertFalse(hasattr(verification, "office_resend_verification"))
		before = self.whatsapps()
		verification.office_unblock_number(row().name)
		self.assertEqual(self.whatsapps(), before)
		self.assertIn("Reply YES to confirm", self.say(self.phone, "HELP")[0])

	def test_fm07_fm08_add_invites_nobody(self):
		self.opt_in(self.phone)
		phone = unique_phone()
		before = self.whatsapps()
		reply = household.add_requester(self.resident.name, self.customer.name, f"{phone} Bola Ade")
		self.assertEqual(reply, "Done. Ask Bola Ade to send HELP to this number to activate their access.")
		self.assertEqual(self.whatsapps(), before)
		self.assertIn("Reply YES to confirm", self.say(phone, "HELP")[0])


class TestNothingWithoutOptIn(OptInBase):
	def test_fm10_fm11_email_only_and_logged(self):
		for who in (self.resident, self.owner):
			self.assertEqual(self.send(who), {"whatsapp": "none", "email": "sent"})
			self.assertEqual(self.logged(who), 1)
		silent = self.contact_with_email("Noemail", unique_phone(), email=False)
		self.assertEqual(self.send(silent), {"whatsapp": "none", "email": "none"})
		self.assertEqual(self.logged(silent), 1)
		self.assertEqual(self.whatsapps(), 0)

	def test_fm12_no_message_type_gets_through(self):
		for key in notify.SETTING_FIELDS:
			self.assertNotEqual(self.send(self.resident, key)["whatsapp"], "sent", key)
		notify.send_role_change(COMPANY, self.resident.name, "Flat 1", "Deputy", "because")
		notify.send_person_notice("access_hold", COMPANY, self.resident.name, ["a"], "s", "t")
		with patch.object(notify, "in_session_window", return_value=True):  # messaged recently, never confirmed
			notify.send_role_change(COMPANY, self.resident.name, "Flat 1", "Deputy", "because")
		self.assertEqual(self.whatsapps(), 0)

	def test_every_estate_started_send_is_refused_by_the_client_itself(self):
		to = "234" + self.phone[1:]
		for call in (
			lambda: client.send_text_message(to, "x"),
			lambda: client.send_template_message(to, "t", ["a"]),
			lambda: client.send_interactive_buttons(to, "x", ["YES"]),
			lambda: client.send_pdf(to, b"%PDF", "a.pdf"),
		):
			self.assertRaises(optin.NotOptedIn, call)
		self.assertEqual(self.whatsapps(), 0)

	def test_fm13_what_was_not_sent_is_never_sent_later(self):
		self.send(self.resident, ref="R-1", dedupe_days=3650)
		reply = self.opt_in(self.phone)
		self.assertTrue(reply[0].startswith("Thank you. Your number is confirmed."))
		before = self.whatsapps()
		self.assertEqual(self.send(self.resident, ref="R-1", dedupe_days=3650)["whatsapp"], "duplicate")
		self.assertEqual(self.whatsapps(), before)
		self.assertEqual(self.send(self.resident, ref="R-2", dedupe_days=3650)["whatsapp"], "sent")

	def test_fm13_fm14_the_reply_after_yes(self):
		self.bill(5000)
		reply = self.opt_in(self.phone)[0]
		self.assertIn("5,000", reply)
		self.assertIn("Pay now: ", reply)
		self.assertIn("Send HELP to see what you can do.", reply)
		phone = unique_phone()
		member = make_contact("Ada", phone)
		add_occupant(frappe.get_doc("Unit", self.unit.name), member, self.customer, role="Household", whatsapp_verified=0)
		reply = self.opt_in(phone)[0]
		self.assertNotIn("balance", reply)
		self.assertIn("Send HELP", reply)

	def test_fm14_nothing_owed_means_no_balance(self):
		reply = self.opt_in(self.phone)[0]
		self.assertNotIn("balance", reply)
		self.assertNotIn("Pay now", reply)

	def test_fm17_a_number_that_said_no_gets_nothing(self):
		with patch.object(verification, "_alert_office"):
			self.say(self.phone, "HELP")
			self.say(self.phone, "NO")
		before = self.whatsapps()
		self.assertEqual(self.send(self.resident), {"whatsapp": "none", "email": "sent"})
		self.assertEqual(self.whatsapps(), before)

	def test_fm18_purging_the_message_log_does_not_undo_opting_in(self):
		self.opt_in(self.phone)
		frappe.db.delete("WhatsApp Message Log")
		self.assertEqual(self.send(self.resident)["whatsapp"], "sent")

	def test_fm20_messaged_but_never_confirmed(self):
		self.say(self.phone, "who is this?")
		self.say(self.phone, "hello")
		before = self.whatsapps()
		self.assertTrue(optin.has_messaged(self.resident.name))
		self.assertEqual(self.send(self.resident), {"whatsapp": "none", "email": "sent"})
		self.assertEqual(self.whatsapps(), before)

	def test_a_desk_tick_is_not_opting_in(self):
		frappe.db.set_value("Unit Occupant", {"parent": self.unit.name, "contact": self.resident.name}, "whatsapp_verified", 1)
		self.assertEqual(self.send(self.resident)["whatsapp"], "none")
		self.assertIn("Reply YES to confirm", self.say(self.phone, "HELP")[0])


class TestOwners(OptInBase):
	def test_fm15_an_owner_is_asked_first_and_then_told_their_balance(self):
		self.bill(7000, customer=self.owner_customer.name)
		reply = self.say(self.owner_phone, "BALANCE")
		self.assertIn("owner of", reply[0])
		self.assertNotIn("7,000", reply[0])
		reply = self.say(self.owner_phone, "YES")[0]
		self.assertIn("7,000", reply)
		self.assertIn("Pay now: ", reply)
		self.assertTrue(optin.is_opted_in(self.owner.name))
		self.assertEqual(self.send(self.owner)["whatsapp"], "sent")

	def test_fm21_a_unit_owner_with_the_landlord_portal_off(self):
		set_estate_setting(self, COMPANY, enable_landlord_portal=0)
		self.opt_in(self.owner_phone)
		self.assertIn("outstanding balance", self.say(self.owner_phone, "BALANCE")[0])
		self.assertIn("logged", self.say(self.owner_phone, "REPORT leaking roof")[0])
		for text in ("LOGIN", "CODE Friend", "USERS"):
			self.assertNotIn("log in", self.say(self.owner_phone, text)[0])

	def test_an_owner_who_says_no_is_blocked(self):
		with patch.object(verification, "_alert_office_owner") as alert:
			self.say(self.owner_phone, "HELP")
			self.say(self.owner_phone, "NO")
		alert.assert_called_once()
		self.assertIn("isn't registered", self.say(self.owner_phone, "HELP")[0])
		self.assertFalse(optin.is_opted_in(self.owner.name))

	def test_an_owner_with_nothing_billed_to_them_can_still_confirm(self):
		phone = unique_phone()
		owner = make_contact("Vacant", phone)
		unit = make_unit(COMPANY, unit_type="Standalone", building_type="Standalone", owner_contact=owner.name)
		self.assertIn(unit_address(unit.name), self.say(phone, "HELP")[0])
		self.say(phone, "YES")
		self.assertIn("Nothing is billed to you", self.say(phone, "BALANCE")[0])


class TestReportAndLists(OptInBase):
	def rows(self):
		from estate_ops.estate_ops.report.not_opted_in.not_opted_in import rows

		return {r["contact"]: r for r in rows(COMPANY)}

	def test_fm19_the_report(self):
		row = self.rows()[self.resident.name]
		self.assertEqual((row["role"], row["status"], row["email"]), ("Primary Resident", "Never messaged", "Yes"))
		self.assertEqual(self.rows()[self.owner.name]["role"], "Owner")
		self.say(self.phone, "HELP")
		self.assertEqual(self.rows()[self.resident.name]["status"], "Messaged, not confirmed")
		self.say(self.phone, "YES")
		self.assertNotIn(self.resident.name, self.rows())
		roles = {r.role for r in frappe.get_doc("Report", "Not Opted In").roles}
		self.assertEqual(roles, {"System Manager", "Estate Administrator", "Estate President", "Estate Office"})

	def test_fm22_billed_and_suspended_as_usual_with_email_only(self):
		self.bill(5000)
		suspension.check_company(COMPANY)
		self.assertEqual(frappe.db.get_value("Unit Suspension", {"unit": self.unit.name, "status": "Active"}, "customer"), self.customer.name)
		self.assertEqual(self.whatsapps(), 0)
		self.assertTrue(self.mail.called)

	def test_fm23_the_week_before_list(self):
		first = add_months(get_first_day(today()), 1)
		day = add_days(first, -7)
		self.bill(5000, due_date=first)
		other = make_unit(COMPANY, unit_type="Standalone", building_type="Standalone")
		confirmed, household_of = make_contact("Conf", unique_phone()), make_customer(f"Conf {frappe.generate_hash(length=6)}")
		add_occupant(other, confirmed, household_of, role="Primary Resident", is_primary=1)
		make_invoice(COMPANY, household_of.name, other.name, first, amount=900)
		with patch("estate_ops.billing.lawma.estate_managers", return_value=["office@example.com"]):
			self.assertEqual(presuspension.send_list(COMPANY, add_days(first, -9)), 0)  # too early
			listed = {r.unit for r in presuspension.due_units(COMPANY, day)}
			self.assertIn(self.unit.name, listed)
			self.assertNotIn(other.name, listed)
			self.assertGreaterEqual(presuspension.send_list(COMPANY, day), 1)
			self.assertEqual(presuspension.send_list(COMPANY, add_days(day, 1)), 0)  # once
		message = self.mail.call_args.kwargs["message"]
		self.assertIn("Rita", message)
		self.assertIn("5,000", message)
		self.assertNotIn("Conf", message)


class TestBackfill(OptInBase):
	def test_only_a_confirmation_on_record_counts(self):
		from estate_ops.patches.whatsapp_optin_backfill import backfill

		def log(phone, body):
			frappe.get_doc({"doctype": "WhatsApp Message Log", "message_id": f"wamid.{frappe.generate_hash(length=12)}", "phone_number": "234" + phone[1:], "message_body": body}).insert(ignore_permissions=True)

		frappe.db.set_value("Unit Occupant", {"parent": self.unit.name, "contact": self.resident.name}, "whatsapp_verified", 1)
		log(self.phone, "YES")
		log(self.owner_phone, "hello")
		backfill()
		self.assertTrue(optin.is_opted_in(self.resident.name))
		self.assertTrue(optin.has_messaged(self.owner.name))
		self.assertFalse(optin.is_opted_in(self.owner.name))
