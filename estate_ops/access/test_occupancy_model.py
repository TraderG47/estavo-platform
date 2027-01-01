"""The occupancy model (docs/occupancy-model-brief.md): Primary Resident / Household /
Staff, landlords, billing routing, escalation, move-out, regrouping, retention,
archive-then-anonymise."""

import json
import secrets
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_years, today

from estate_ops.access import household, service
from estate_ops.utils import billing
from estate_ops.utils.estate_test_fixtures import add_occupant, make_company, make_contact, make_customer, set_estate_setting, unique_phone
from estate_ops.utils.address import unit_address
from estate_ops.whatsapp import audience as aud
from estate_ops.whatsapp import commands
from estate_ops.whatsapp import commands
from estate_ops.whatsapp.contacts import resolve_active_occupant_row, resolve_owner


def send(contact, customer, text):
	_label, parts = commands.dispatch(contact.name, customer.name, text)
	return parts[0]


def resolve_landlord(phone):
	record = resolve_owner(phone)
	return (record.contact, record.customer) if record else (None, None)


class OccupancyBase(IntegrationTestCase):
	"""A building owned by a landlord (not living there) with two standalone units."""

	def setUp(self):
		self.company = make_company()
		self.landlord_customer = make_customer("Landlord Estates Ltd")
		self.landlord_phone = unique_phone()
		self.landlord = make_contact("Larry", self.landlord_phone)
		self.building = frappe.get_doc(
			{
				"doctype": "Building",
				"building_name": f"Test Building {secrets.token_hex(4)}",
				"company": self.company,
				"building_type": "Flats",
				"owner_customer": self.landlord_customer.name,
				"owner_contact": self.landlord.name,
			}
		).insert(ignore_permissions=True)

		self.customer = make_customer("Rita Household")
		self.rita_phone = unique_phone()
		self.rita = make_contact("Rita", self.rita_phone)
		self.unit = self._unit()
		add_occupant(self.unit, self.rita, self.customer, role="Primary Resident")

		self.ada = make_contact("Ada", unique_phone())
		add_occupant(self.unit, self.ada, self.customer, role="Household", can_generate_codes=1)
		self.sam = make_contact("Sam", unique_phone())
		add_occupant(self.unit, self.sam, self.customer, role="Staff", can_generate_codes=0)

		self.other_unit = self._unit()  # a second flat in the same building, separate household

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def _unit(self):
		return frappe.get_doc(
			{
				"doctype": "Unit",
				"unit_name": f"Test Unit {secrets.token_hex(4)}",
				"company": self.company,
				"building": self.building.name,
			}
		).insert(ignore_permissions=True)

	def _user(self, *roles, user_type="System User"):
		email = f"occ.{frappe.generate_hash(length=8)}@occupancy-test.example"
		frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": "T", "send_welcome_email": 0, "user_type": user_type, "roles": [{"role": r} for r in roles]}
		).insert(ignore_permissions=True)
		return email

	def _codes(self, unit=None):
		return frappe.get_all("Access Code", filters={"unit": (unit or self.unit).name}, fields=["*"])


# -- 1. the model -----------------------------------------------------------------


class TestOccupancyModel(OccupancyBase):
	def test_unit_derives_occupant_status_and_primary_flag(self):
		unit = frappe.get_doc("Unit", self.unit.name)
		self.assertEqual((unit.occupant, unit.status), (self.customer.name, "Occupied"))
		self.assertEqual([(r.role, r.is_primary) for r in unit.occupants], [("Primary Resident", 1), ("Household", 0), ("Staff", 0)])
		self.assertEqual(frappe.get_doc("Unit", self.other_unit.name).status, "Vacant")

	def test_primary_resident_always_may_request_codes(self):
		row = frappe.get_doc("Unit", self.unit.name).occupants[0]
		self.assertEqual(row.can_generate_codes, 1)

	def test_exactly_one_active_primary_resident(self):
		unit = frappe.get_doc("Unit", self.unit.name)
		unit.append("occupants", {"contact": self.landlord.name, "customer": self.customer.name, "role": "Primary Resident", "active_from": add_days(today(), -1)})
		with self.assertRaises(frappe.ValidationError):
			unit.save(ignore_permissions=True)

	def test_a_new_primary_is_fine_once_the_old_one_has_ended(self):
		unit = frappe.get_doc("Unit", self.unit.name)
		unit.occupants[0].active_to = add_days(today(), -1)
		unit.append("occupants", {"contact": self.landlord.name, "customer": self.customer.name, "role": "Primary Resident", "active_from": today()})
		unit.save(ignore_permissions=True)
		self.assertEqual(frappe.get_doc("Unit", self.unit.name).status, "Occupied")

	def test_no_owner_or_tenant_roles(self):
		options = frappe.get_meta("Unit Occupant").get_field("role").options.split("\n")
		self.assertEqual(options, ["Primary Resident", "Deputy", "Household", "Staff"])

	def test_owner_occupier_flag_is_automatic(self):
		self.assertEqual(frappe.get_doc("Unit", self.unit.name).owner_occupied, 0)  # Rita rents from Landlord Estates
		# the landlord lives in the other flat: same Contact as Building.owner_contact
		add_occupant(self.other_unit, self.landlord, self.landlord_customer, role="Primary Resident")
		self.assertEqual(frappe.get_doc("Unit", self.other_unit.name).owner_occupied, 1)
		# ...also when only the Customer matches
		self.building.db_set("owner_contact", None)
		unit = frappe.get_doc("Unit", self.other_unit.name)
		unit.save(ignore_permissions=True)
		self.assertEqual(unit.owner_occupied, 1)

	def test_owner_occupier_flag_clears_when_the_primary_changes(self):
		add_occupant(self.other_unit, self.landlord, self.landlord_customer, role="Primary Resident")
		unit = frappe.get_doc("Unit", self.other_unit.name)
		unit.occupants[0].active_to = add_days(today(), -1)
		unit.save(ignore_permissions=True)
		self.assertEqual((unit.owner_occupied, unit.status), (0, "Vacant"))

	def test_building_owner_contact_created_from_whatsapp_number(self):
		phone = unique_phone()
		building = frappe.get_doc(
			{"doctype": "Building", "building_name": f"B {secrets.token_hex(4)}", "company": self.company,
			 "owner_customer": self.landlord_customer.name, "owner_first_name": "Olu", "owner_last_name": "Owner", "owner_whatsapp": phone}
		).insert(ignore_permissions=True)
		self.assertTrue(building.owner_contact)
		self.assertEqual(frappe.db.get_value("Contact", building.owner_contact, "mobile_no"), phone)
		again = frappe.get_doc(
			{"doctype": "Building", "building_name": f"B {secrets.token_hex(4)}", "company": self.company,
			 "owner_first_name": "Olu", "owner_whatsapp": phone}
		).insert(ignore_permissions=True)
		self.assertEqual(again.owner_contact, building.owner_contact)  # same number: reused


# -- 2. menus by role -------------------------------------------------------------------

BILLING = {"BALANCE": "1", "STATUS": "2", "STATEMENT": "3", "RECEIPT": "4", "PAY": "5"}
HOUSEHOLD = {"USERS": "15", "LIST": "15", "ADD 08011112222 X Y": "12", "REMOVE 2": "13"}
PORTAL = {"LOGIN": "7", "RESET": "8"}


class TestMenusByRole(OccupancyBase):
	def test_primary_resident_gets_the_full_menu(self):
		text = send(self.rita, self.customer, "HELP")
		for word in ("BALANCE", "STATUS", "STATEMENT", "RECEIPT", "PAY", "REPORT <description>", "LOGIN", "RESET", "CODE <visitor>",
		             "CODES -", "CODES REPORT", "USERS", "ADD <phone>", "REMOVE <number>"):
			self.assertIn(word, text, word)
		self.assertNotIn("SPECIAL", text)  # only with the right

	def test_household_and_staff_help_shows_only_their_own_commands(self):
		for member in (self.ada, self.sam):
			text = send(member, self.customer, "HELP")
			self.assertIn("HELP - show this list", text)
			for hidden in ("REPORT <description>", "BALANCE", "STATUS", "STATEMENT", "RECEIPT", "PAY", "LOGIN", "RESET", "USERS", "ADD <phone>", "REMOVE", "SPECIAL", "DEPUTY"):
				self.assertNotIn(hidden, text, f"{hidden} shown to {member.name}")
		ada_help = send(self.ada, self.customer, "HELP")  # may request codes
		for shown in ("CODE <visitor>", "CODES -", "CODES REPORT"):
			self.assertIn(shown, ada_help)
		sam_help = send(self.sam, self.customer, "HELP")  # no code rights: only HELP
		for hidden in ("CODE <visitor>", "CODES REPORT"):
			self.assertNotIn(hidden, sam_help)

	def test_special_only_when_the_estate_manager_granted_it(self):
		self.assertIn("not authorised for special codes", send(self.ada, self.customer, "SPECIAL Plumbers 2 1d"))
		unit = frappe.get_doc("Unit", self.unit.name)
		for row in unit.occupants:
			if row.contact == self.ada.name:
				row.can_generate_special_codes = 1
		unit.save()  # Administrator == manager
		self.assertIn("SPECIAL", send(self.ada, self.customer, "HELP"))
		self.assertIn("Access code:", send(self.ada, self.customer, "SPECIAL Plumbers 2 1d"))

	def test_members_are_declined_billing_household_and_portal_by_word_and_number(self):
		for member in (self.ada, self.sam):
			for text in BILLING:
				self.assertEqual(
					send(member, self.customer, text),
					f"Billing and payments for {self.unit.name} are managed by the primary resident, Rita. Please ask them, or contact the estate office.",
					text,
				)
			# A number outside a member's own menu is not a command for them: they just see their menu.
			for number in ("7", "8", "9", "12", "13", "15"):
				self.assertIn("Reply with any of these", send(member, self.customer, number), number)
			for text in HOUSEHOLD:
				self.assertEqual(send(member, self.customer, text), "Only the primary resident, Rita, can view or manage household members.", text)
			for text in PORTAL:
				self.assertEqual(send(member, self.customer, text), "Portal access is available to the primary resident and the deputy only.", text)

	def test_unknown_command_shows_the_restricted_menu(self):
		for member in (self.ada, self.sam):
			text = send(member, self.customer, "gibberish")
			self.assertIn("Reply with any of these", text)
			self.assertNotIn("BALANCE", text)
			self.assertNotIn("Unknown command", text)
		self.assertIn("Unknown command", send(self.rita, self.customer, "gibberish"))

	def test_members_keep_code_codes_report_and_codes_report(self):
		self.assertIn("Access code:", send(self.ada, self.customer, "CODE Friend 1h"))
		self.assertIn("Active access codes", send(self.ada, self.customer, "CODES"))
		number = {cid: n for n, cid in commands.numbered_menu(self.ada.name, self.customer.name).items()}["CODES"]
		self.assertIn("Active access codes", send(self.ada, self.customer, number))
		_label, parts = commands.dispatch(self.ada.name, self.customer.name, "CODES REPORT")
		self.assertEqual(parts[0][0], "pdf")
		self.assertIn("1 code(s)", parts[0][3])  # her own codes only
		declined = "Issues for " + __import__("estate_ops.utils.address", fromlist=["x"]).unit_address(self.unit.name) + " are raised by the primary resident or deputy."
		self.assertEqual(send(self.ada, self.customer, "REPORT Gate light is out"), declined)  # Household and Staff are codes-only
		self.assertEqual(send(self.sam, self.customer, "REPORT Gate light is out"), declined)

	def test_numbers_obey_the_same_rules_as_words(self):
		menu = commands.numbered_menu(self.rita.name, self.customer.name)
		num = {cid: n for n, cid in menu.items()}
		for word, number in (("BALANCE", num["BALANCE"]), ("USERS", num["USERS"]), ("LOGIN", num["LOGIN"]), ("REMOVE 2", num["REMOVE"] + " 2")):
			import re

			def same(text):
				text = re.sub(r"/l/[A-Za-z0-9_\-]+", "/l/TOKEN", str(text))  # magic links differ per call
				return re.sub(r"/p/[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+", "/p/TOKEN", text)  # so do pay links: the signed token carries its expiry second

			self.assertEqual(same(send(self.rita, self.customer, word)), same(send(self.rita, self.customer, number)))
		# a member's number is checked against the menu *they* were shown
		self.assertEqual(
			send(self.ada, self.customer, "BALANCE"),
			f"Billing and payments for {self.unit.name} are managed by the primary resident, Rita. Please ask them, or contact the estate office.",
		)
		self.assertNotIn("managed by the primary resident", send(self.ada, self.customer, num["BALANCE"]))

	def test_primary_menu_numbers_work(self):
		self.assertIn("outstanding balance", send(self.rita, self.customer, "1"))
		number = {cid: n for n, cid in commands.numbered_menu(self.rita.name, self.customer.name).items()}["USERS"]
		self.assertIn("Household members", send(self.rita, self.customer, number))

	def test_each_persons_menu_is_numbered_without_gaps(self):
		import re

		for who in (self.rita, self.ada):
			menu = commands.numbered_menu(who.name, self.customer.name)
			self.assertEqual(sorted(menu, key=int), [str(i) for i in range(len(menu))], who.name)
			lines = send(who, self.customer, "HELP").splitlines()[1:]
			self.assertEqual([int(re.match(r"(\d+)\.", l).group(1)) for l in lines], list(range(len(lines))))
		# the numbering differs by what each person can see
		self.assertNotEqual(
			commands.numbered_menu(self.rita.name, self.customer.name), commands.numbered_menu(self.ada.name, self.customer.name)
		)

	def test_a_number_means_what_the_last_shown_menu_said(self):
		send(self.rita, self.customer, "HELP")
		frappe.cache().set_value(
			commands._menu_key(self.rita.name, self.customer.name), {"0": "HELP", "1": "STATUS"}, expires_in_sec=600
		)
		self.assertEqual(commands.dispatch(self.rita.name, self.customer.name, "1")[0], "STATUS")
		self.assertIn("Unknown command", commands.dispatch(self.rita.name, self.customer.name, "2")[1][0])
		# words keep working regardless of the stored menu
		self.assertEqual(commands.dispatch(self.rita.name, self.customer.name, "BALANCE")[0], "BALANCE")
		# and HELP re-issues a fresh, complete menu
		send(self.rita, self.customer, "HELP")
		self.assertEqual(commands.dispatch(self.rita.name, self.customer.name, "1")[0], "BALANCE")

	def test_primary_resident_is_admin_of_their_own_unit_only(self):
		send(self.rita, self.customer, "CODE Visitor")
		self.assertEqual(len(self._codes()), 1)
		self.assertEqual(self._codes(self.other_unit), [])
		text = send(self.rita, self.customer, "USERS")
		self.assertIn(unit_address(self.unit.name), text)
		self.assertNotIn(self.other_unit.name, text)

	def test_resident_landlord_is_primary_only_of_the_unit_they_live_in(self):
		add_occupant(self.other_unit, self.landlord, self.landlord_customer, role="Primary Resident")
		self.assertEqual(aud.audience_for(self.landlord.name, self.landlord_customer.name), aud.PRIMARY)
		send(self.landlord, self.landlord_customer, "CODE Guest")
		self.assertEqual(len(self._codes(self.other_unit)), 1)
		self.assertEqual(self._codes(self.unit), [])  # nothing in Rita's flat
		users = send(self.landlord, self.landlord_customer, "USERS")
		self.assertNotIn("Rita", users)
		self.assertNotIn(self.unit.name, users)
		occupancy = service.get_occupancy(self.landlord.name, None)
		self.assertEqual(occupancy.unit, self.other_unit.name)


class TestLandlordMenu(OccupancyBase):
	def test_landlord_audience_and_resolution(self):
		self.assertEqual(aud.audience_for(self.landlord.name, self.landlord_customer.name), aud.LANDLORD)
		self.assertEqual(resolve_landlord(self.landlord_phone), (self.landlord.name, self.landlord_customer.name))
		self.assertIsNone(resolve_active_occupant_row(self.landlord_phone))  # not a household member
		self.assertEqual(resolve_landlord(unique_phone()), (None, None))

	def test_help_lists_only_account_commands_and_report(self):
		text = send(self.landlord, self.landlord_customer, "HELP")
		for shown in ("BALANCE", "STATEMENT", "PAY", "RECEIPT", "REPORT <description>"):
			self.assertIn(shown, text)
		for hidden in ("STATUS", "LOGIN", "RESET", "CODE", "SPECIAL", "USERS", "ADD", "REMOVE"):
			self.assertNotIn(hidden, text, hidden)

	def test_allowed_commands_use_the_owner_billed_account(self):
		self.assertIn("outstanding balance", send(self.landlord, self.landlord_customer, "BALANCE"))
		self.assertIn("outstanding balance", send(self.landlord, self.landlord_customer, "1"))
		self.assertNotIn("LOGIN", send(self.landlord, self.landlord_customer, "BALANCE"))  # they can't use LOGIN
		pay = send(self.landlord, self.landlord_customer, "PAY")
		self.assertIn("Amount due", pay)

	def test_report_logs_a_property_issue(self):
		reply = send(self.landlord, self.landlord_customer, "REPORT Roof leaking over the stairwell")
		self.assertIn("logged", reply)
		issue = frappe.get_all("Issue", filters={"contact": self.landlord.name}, fields=["subject", "customer"], limit=1)[0]
		self.assertIn("Property issue", issue.subject)
		self.assertIn(self.building.name, issue.subject)
		self.assertEqual(issue.customer, self.landlord_customer.name)

	def test_everything_else_is_declined_with_the_landlord_message(self):
		expected = "Access codes and household management are handled by the resident of each unit."
		for text in ("CODE Friend", "SPECIAL X 2 1d", "CODES", "CODES REPORT", "USERS", "ADD 08011112222 A B", "REMOVE 2", "LOGIN", "RESET", "STATUS", "gibberish",
		            "6", "9", "11", "15"):
			self.assertEqual(send(self.landlord, self.landlord_customer, text), expected, text)

	def test_landlord_has_no_access_code_rights(self):
		self.assertIsNone(service.get_occupancy(self.landlord.name, self.landlord_customer.name))
		self.assertFalse(service.is_standard_eligible(self.landlord.name, self.landlord_customer.name))
		self.assertEqual(self._codes(), [])

	def test_a_landlord_who_is_a_former_resident_is_unregistered(self):
		frappe.db.set_value("Contact", self.landlord.name, "estate_resident_status", "Former Resident")
		self.assertEqual(resolve_landlord(self.landlord_phone), (None, None))
		self.assertIsNone(aud.audience_for(self.landlord.name, self.landlord_customer.name))
		self.assertEqual(commands.dispatch(self.landlord.name, self.landlord_customer.name, "BALANCE")[1], [commands.UNREGISTERED_REPLY])


# -- 3. billing routing -------------------------------------------------------------


class TestBillingRouting(OccupancyBase):
	def test_occupant_billed_goes_to_the_primary_and_owner_billed_to_the_landlord(self):
		self.assertEqual(billing.billed_customer(self.unit.name, "Occupant"), self.customer.name)
		self.assertEqual(billing.billed_customer(self.unit.name, "Owner"), self.landlord_customer.name)

	def test_owner_occupier_gets_both_kinds_on_one_account(self):
		add_occupant(self.other_unit, self.landlord, self.landlord_customer, role="Primary Resident")
		self.assertEqual(billing.billed_customer(self.other_unit.name, "Occupant"), self.landlord_customer.name)
		self.assertEqual(billing.billed_customer(self.other_unit.name, "Owner"), self.landlord_customer.name)

	def test_owner_occupier_matched_by_contact_still_uses_one_account(self):
		own = make_customer("Landlord personal")
		add_occupant(self.other_unit, self.landlord, own, role="Primary Resident")  # same person, different Customer
		self.assertEqual(frappe.get_doc("Unit", self.other_unit.name).owner_occupied, 1)
		self.assertEqual(billing.billed_customer(self.other_unit.name, "Owner"), own.name)
		self.assertEqual(billing.billed_customer(self.other_unit.name, "Occupant"), own.name)

	def test_vacant_unit_has_nobody_to_bill_for_occupant_charges(self):
		self.assertIsNone(billing.billed_customer(self.other_unit.name, "Occupant"))
		self.assertEqual(billing.billed_customer(self.other_unit.name, "Owner"), self.landlord_customer.name)

	def test_former_resident_is_never_billed_again(self):
		frappe.db.set_value("Customer", self.customer.name, "moved_out", 1)
		self.assertIsNone(billing.billed_customer(self.unit.name, "Occupant"))
		self.assertFalse(billing.is_billable(self.customer.name))
		self.assertTrue(billing.is_billable(self.landlord_customer.name))

	def test_unknown_party_is_an_error(self):
		with self.assertRaises(frappe.ValidationError):
			billing.billed_customer(self.unit.name, "Somebody")


# -- 4. escalation ---------------------------------------------------------------------


class TestEscalation(OccupancyBase):
	def setUp(self):
		super().setUp()
		frappe.db.set_value("Customer", self.customer.name, "estate_status_override", "Force Suspended")
		self.landlord_email = f"landlord.{frappe.generate_hash(length=6)}@owners.example"
		contact = frappe.get_doc("Contact", self.landlord.name)
		contact.append("email_ids", {"email_id": self.landlord_email, "is_primary": 1})
		contact.save(ignore_permissions=True)
		set_estate_setting(self, self.company, notifications_enabled=1)  # master switch is OFF by default

	def _run(self):
		from estate_ops.portal import escalation

		with patch.object(frappe, "sendmail") as mail, patch.object(frappe.db, "commit"):
			escalation.notify_owners_of_suspensions()
		return [c for c in mail.call_args_list if self.landlord_email in c.kwargs.get("recipients", [])]

	def test_building_owner_is_told_once_with_no_amounts_or_personal_details(self):
		calls = self._run()
		self.assertEqual(len(calls), 1)
		body = calls[0].kwargs["message"] + calls[0].kwargs["subject"]
		self.assertIn(f"The account for {self.unit.name} in your property is overdue", body)
		for forbidden in ("Rita", "Ada", self.customer.name, self.rita_phone, "NGN", "₦"):
			self.assertNotIn(forbidden, body)
		self.assertEqual(str(frappe.db.get_value("Unit", self.unit.name, "suspension_notified_on")), today())
		self.assertEqual(self._run(), [])  # not again

	def test_recovery_clears_the_marker_so_a_later_suspension_is_reported_again(self):
		self._run()
		frappe.db.set_value("Customer", self.customer.name, "estate_status_override", "Force Active")
		self._run()
		self.assertIsNone(frappe.db.get_value("Unit", self.unit.name, "suspension_notified_on"))
		frappe.db.set_value("Customer", self.customer.name, "estate_status_override", "Force Suspended")
		self.assertEqual(len(self._run()), 1)

	def test_on_by_default_and_switchable_off(self):
		from estate_ops.estate_ops.doctype.estate_settings.estate_settings import DEFAULTS, get_setting

		self.assertEqual(DEFAULTS["escalate_suspended_to_owner"], 1)  # on by default
		set_estate_setting(self, self.company, escalate_suspended_to_owner=1)
		self.assertEqual(len(self._run()), 1)
		frappe.db.set_value("Unit", self.unit.name, "suspension_notified_on", None)
		set_estate_setting(self, self.company, escalate_suspended_to_owner=0)
		self.assertEqual(get_setting(self.company, "escalate_suspended_to_owner"), 0)
		self.assertEqual(self._run(), [])

	def test_owner_occupier_is_not_told_about_themselves(self):
		add_occupant(self.other_unit, self.landlord, self.landlord_customer, role="Primary Resident")
		frappe.db.set_value("Customer", self.landlord_customer.name, "estate_status_override", "Force Suspended")
		calls = [c for c in self._run() if self.other_unit.name in c.kwargs["message"]]
		self.assertEqual(calls, [])

	def test_placeholder_owner_email_is_never_mailed(self):
		contact = frappe.get_doc("Contact", self.landlord.name)
		contact.email_ids = []
		contact.append("email_ids", {"email_id": f"x.{frappe.generate_hash(length=5)}@residents.invalid", "is_primary": 1})
		contact.save(ignore_permissions=True)
		from estate_ops.portal import escalation

		with patch.object(frappe, "sendmail") as mail:
			self.assertFalse(escalation.notify_owner(self.unit.name))
		mail.assert_not_called()

	def test_whatsapp_template_is_used_when_configured(self):
		set_estate_setting(self, self.company, owner_escalation_template="owner_overdue")
		from estate_ops.portal import escalation
		from estate_ops.whatsapp import optin

		optin.record_opt_in(self.landlord.name)  # no WhatsApp without it

		with patch.object(frappe, "sendmail"), patch("estate_ops.whatsapp.notify.client.send_template_message") as tmpl:
			escalation.notify_owner(self.unit.name)
		tmpl.assert_called_once()
		self.assertEqual(tmpl.call_args.args[1:], ("owner_overdue", [self.unit.name]))


# -- 5. move-out and regrouping ------------------------------------------------------


class TestMoveOutAndRegroup(OccupancyBase):
	def _move_out(self, contact, as_roles=("Estate Administrator",)):
		from estate_ops.portal.archive import archive_occupant

		unit = frappe.get_doc("Unit", self.unit.name)
		row = next(r for r in unit.occupants if r.contact == contact.name)
		set_estate_setting(self, unit.company, enable_two_step_moveout=0)
		frappe.set_user(self._user(*as_roles))
		try:
			return archive_occupant(self.unit.name, row.name)
		finally:
			frappe.set_user("Administrator")

	def test_move_out_is_an_estate_office_or_administrator_action(self):
		"""Spec 10: move-in/out is the Estate Office's (and the Estate Administrator's, which runs all operations)."""
		for roles in (("Finance Office",), ("Security Gate",), ("Estate President",)):
			with self.assertRaises(frappe.PermissionError):
				self._move_out(self.ada, roles)
		self._move_out(self.ada, ("Estate Office",))
		self._move_out(self.sam, ("System Manager",))

	def test_former_resident_loses_everything_at_once(self):
		send(self.ada, self.customer, "CODE Visitor")
		self.assertEqual(self._codes()[0]["status"], "Active")
		user_email = self._user("Customer", user_type="Website User")
		frappe.db.set_value("Contact", {"user": user_email}, "user", None)
		frappe.db.set_value("Contact", self.ada.name, "user", user_email)

		self._move_out(self.ada)

		self.assertEqual(frappe.db.get_value("Contact", self.ada.name, "estate_resident_status"), "Former Resident")
		self.assertEqual(str(frappe.db.get_value("Contact", self.ada.name, "estate_move_out_date")), today())
		# WhatsApp: treated as unregistered
		self.assertIsNone(resolve_active_occupant_row(frappe.db.get_value("Contact", self.ada.name, "mobile_no")))
		self.assertIsNone(aud.audience_for(self.ada.name, self.customer.name))
		self.assertEqual(commands.dispatch(self.ada.name, self.customer.name, "HELP")[1], [commands.UNREGISTERED_REPLY])
		# portal login disabled
		self.assertEqual(frappe.db.get_value("User", user_email, "enabled"), 0)
		# unused codes cancelled, household rights gone
		self.assertEqual(self._codes()[0]["status"], "Cancelled")
		self.assertIsNone(service.get_occupancy(self.ada.name, None))
		row = frappe.db.get_value("Unit Occupant", {"contact": self.ada.name, "parent": self.unit.name}, ["can_generate_codes", "can_generate_special_codes"])
		self.assertEqual(tuple(row), (0, 0))
		# records stay: the Contact and the (cancelled) code still exist
		self.assertTrue(frappe.db.exists("Contact", self.ada.name))
		self.assertEqual(len(self._codes()), 1)

	def test_household_member_leaving_does_not_touch_the_households_account(self):
		self._move_out(self.ada)
		self.assertEqual(frappe.db.get_value("Customer", self.customer.name, "moved_out"), 0)
		self.assertEqual(billing.billed_customer(self.unit.name, "Occupant"), self.customer.name)

	def test_primary_resident_leaving_stops_all_future_billing_and_flags_debt(self):
		_make_invoice(self.company, self.customer.name)  # 5000 owed
		with patch("estate_ops.portal.archive._stop_unit_subscriptions") as stop:
			result = self._move_out(self.rita)
		stop.assert_called_once_with(self.unit.name, self.customer.name)
		self.assertEqual(result["outstanding"], 5000)
		self.assertEqual(frappe.db.get_value("Customer", self.customer.name, ["moved_out", "estate_former_resident_debt", "disabled"]), (1, 1, 0))
		self.assertIsNone(billing.billed_customer(self.unit.name, "Occupant"))
		self.assertEqual(frappe.get_doc("Unit", self.unit.name).status, "Vacant")  # no Primary Resident any more

	def test_customer_is_disabled_once_the_balance_is_zero(self):
		result = self._move_out(self.rita)  # nothing owed
		self.assertTrue(result["customer_disabled"])
		self.assertEqual(frappe.db.get_value("Customer", self.customer.name, ["disabled", "estate_former_resident_debt"]), (1, 0))

	def test_later_payment_clears_the_debt_flag_and_disables_the_customer(self):
		from estate_ops.portal.archive import settle_moved_out_customer_if_cleared

		invoice = _make_invoice(self.company, self.customer.name)
		self._move_out(self.rita)
		self.assertEqual(frappe.db.get_value("Customer", self.customer.name, "estate_former_resident_debt"), 1)
		frappe.db.set_value("Sales Invoice", invoice.name, "outstanding_amount", 0)  # as a final payment would
		settle_moved_out_customer_if_cleared(self.customer.name)
		self.assertEqual(frappe.db.get_value("Customer", self.customer.name, ["disabled", "estate_former_resident_debt"]), (1, 0))

	def test_regroup_moves_a_household_member_and_keeps_their_history(self):
		from estate_ops.portal.regroup import regroup_resident

		add_occupant(self.other_unit, self.landlord, self.landlord_customer, role="Primary Resident")
		send(self.ada, self.customer, "CODE Old unit visitor")
		row = next(r for r in frappe.get_doc("Unit", self.unit.name).occupants if r.contact == self.ada.name)
		regroup_resident(self.unit.name, row.name, self.other_unit.name, "Household")

		self.assertEqual(frappe.db.get_value("Contact", self.ada.name, "estate_resident_status") or "Resident", "Resident")  # NOT a Former Resident
		new = service.get_occupancy(self.ada.name, None)
		self.assertEqual((new.unit, new.role), (self.other_unit.name, "Household"))
		self.assertEqual(new.customer, self.landlord_customer.name)  # the new household's account
		self.assertEqual(self._codes()[0]["status"], "Cancelled")  # unused codes of the old unit
		self.assertTrue(frappe.db.exists("Contact", self.ada.name))  # same person, history carries over

	def test_regroup_as_primary_needs_a_vacant_primary_slot_and_keeps_the_customer(self):
		from estate_ops.portal.regroup import regroup_resident

		row = next(r for r in frappe.get_doc("Unit", self.unit.name).occupants if r.contact == self.rita.name)
		regroup_resident(self.unit.name, row.name, self.other_unit.name, "Primary Resident")
		new = service.get_occupancy(self.rita.name, None)
		self.assertEqual((new.unit, new.role, new.customer), (self.other_unit.name, "Primary Resident", self.customer.name))
		self.assertEqual(frappe.get_doc("Unit", self.other_unit.name).occupant, self.customer.name)

	def test_regroup_to_a_unit_without_a_primary_is_refused_for_household(self):
		from estate_ops.portal.regroup import regroup_resident

		row = next(r for r in frappe.get_doc("Unit", self.unit.name).occupants if r.contact == self.ada.name)
		with self.assertRaises(frappe.ValidationError):
			regroup_resident(self.unit.name, row.name, self.other_unit.name, "Household")

	def test_regroup_is_an_estate_manager_action(self):
		from estate_ops.portal.regroup import regroup_resident

		row = next(r for r in frappe.get_doc("Unit", self.unit.name).occupants if r.contact == self.ada.name)
		frappe.set_user(self._user("Estate Office"))
		with self.assertRaises(frappe.PermissionError):
			regroup_resident(self.unit.name, row.name, self.other_unit.name, "Household")


# -- 6. retention -------------------------------------------------------------------------


class TestRetention(OccupancyBase):
	def _former(self, years_ago):
		frappe.db.set_value("Contact", self.ada.name, {"estate_resident_status": "Former Resident", "estate_move_out_date": add_years(today(), -years_ago)})

	def test_flagged_only_after_ten_years(self):
		from estate_ops.retention.jobs import flag_retention_due

		self._former(9)
		self.assertNotIn(self.ada.name, flag_retention_due())
		self._former(10)
		frappe.db.set_value("Contact", self.ada.name, "estate_move_out_date", add_days(add_years(today(), -10), -1))
		self.assertIn(self.ada.name, flag_retention_due())
		self.assertEqual(frappe.db.get_value("Contact", self.ada.name, "estate_retention_review_due"), 1)
		self.assertNotIn(self.ada.name, flag_retention_due())  # idempotent

	def test_it_never_purges(self):
		from estate_ops.retention.jobs import flag_retention_due

		self._former(15)
		flag_retention_due()
		self.assertTrue(frappe.db.exists("Contact", self.ada.name))
		self.assertEqual(frappe.db.get_value("Contact", self.ada.name, "estate_anonymised"), 0)
		self.assertEqual(frappe.db.get_value("Contact", self.ada.name, "first_name"), "Ada")

	def test_current_residents_are_never_flagged(self):
		from estate_ops.retention.jobs import flag_retention_due

		self.assertNotIn(self.rita.name, flag_retention_due())

	def test_period_is_an_estate_setting(self):
		from estate_ops.retention.jobs import flag_retention_due

		set_estate_setting(self, self.company, former_resident_retention_years=5)
		self._former(6)
		self.assertIn(self.ada.name, flag_retention_due())

	def test_former_residents_report(self):
		from estate_ops.estate_ops.report.former_residents.former_residents import execute

		self._former(11)
		frappe.db.set_value("Customer", self.customer.name, "estate_former_resident_debt", 1)
		_cols, data = execute({})
		row = next(r for r in data if r["contact"] == self.ada.name)
		self.assertEqual(row["former_unit"], self.unit.name)
		self.assertEqual(row["owing"], "Former resident, balance outstanding")
		self.assertEqual(str(row["retention_until"]), str(add_years(add_years(today(), -11), 10)))
		self.assertEqual([r["contact"] for r in execute({"owing": 1})[1] if r["contact"] == self.rita.name], [])
		for role in ("Finance Office", "Security Gate"):  # the occupant roles and the readers see it; nobody else
			frappe.set_user(self._user(role))
			with self.assertRaises(frappe.PermissionError):
				execute({})


# -- 7. archive, then anonymise --------------------------------------------------------------


class TestArchiveThenAnonymise(OccupancyBase):
	def setUp(self):
		super().setUp()
		import pyrage

		self.identity = pyrage.x25519.Identity.generate()
		self.recipient = str(self.identity.to_public())
		self.uploads = {}

		def fake_upload(key, ciphertext):
			import hashlib

			self.uploads[key] = ciphertext
			return {"key": key, "bytes": len(ciphertext), "sha256": hashlib.sha256(ciphertext).hexdigest()}

		self.upload_patch = patch("estate_ops.retention.archive.upload_and_verify", side_effect=fake_upload)
		self.config_patch = patch("estate_ops.retention.archive._config", return_value={"age_recipient": self.recipient})
		self.upload_patch.start()
		self.config_patch.start()

		# Ada: a former resident with a portal user, codes, message logs and an issue.
		self.ada_phone = frappe.db.get_value("Contact", self.ada.name, "mobile_no")
		contact = frappe.get_doc("Contact", self.ada.name)
		contact.append("email_ids", {"email_id": f"ada.{frappe.generate_hash(length=5)}@private.example", "is_primary": 1})
		contact.save(ignore_permissions=True)
		self.ada_email = contact.email_ids[0].email_id
		self.user = self._user("Customer", user_type="Website User")
		frappe.db.set_value("Contact", {"user": self.user}, "user", None)  # User.insert made its own Contact
		frappe.db.set_value("Contact", self.ada.name, "user", self.user)
		send(self.ada, self.customer, "CODE Visitor for Ada")
		frappe.get_doc({"doctype": "WhatsApp Message Log", "message_id": frappe.generate_hash(length=12), "phone_number": self.ada_phone,
		                "message_body": "my private message", "contact": self.ada.name}).insert(ignore_permissions=True)
		frappe.get_doc({"doctype": "Issue", "subject": "The gate is broken", "customer": self.customer.name, "contact": self.ada.name, "raised_by": self.ada_email}).insert(ignore_permissions=True)
		from estate_ops.portal.archive import archive_occupant

		row = next(r for r in frappe.get_doc("Unit", self.unit.name).occupants if r.contact == self.ada.name)
		set_estate_setting(self, self.company, enable_two_step_moveout=0)
		archive_occupant(self.unit.name, row.name)

	def tearDown(self):
		self.upload_patch.stop()
		self.config_patch.stop()
		super().tearDown()

	def _purge(self, contact=None, **overrides):
		from estate_ops.retention import archive

		contact = contact or self.ada.name
		p = archive.preview(contact)
		return archive.archive_purge(contact, overrides.get("confirm", p["confirm_with"]), overrides.get("token", p["token"]))

	def test_preview_shows_what_will_happen(self):
		from estate_ops.retention import archive

		p = archive.preview(self.ada.name)
		self.assertEqual(p["will_export_and_anonymise"]["access_codes"], 1)
		self.assertEqual(p["will_export_and_anonymise"]["message_logs"], 1)
		self.assertEqual(p["will_delete"]["portal_user"], 1)
		self.assertTrue(p["customer_shared_with_current_residents"])  # Ada shares Rita's account
		self.assertEqual(p["confirm_with"], f"PURGE {self.ada.name}")

	def test_administrator_only_former_residents_only_typed_confirmation_and_preview_token(self):
		"""Archive/purge is the Estate Administrator's (decision log, 1b): no estate user holds System Manager."""
		from estate_ops.retention import archive

		p = archive.preview(self.ada.name)
		frappe.set_user(self._user("Estate Administrator"))
		self.assertEqual(archive.preview(self.ada.name)["confirm_with"], p["confirm_with"])
		frappe.set_user(self._user("Estate Office"))
		with self.assertRaises(frappe.PermissionError):
			archive.preview(self.ada.name)
		with self.assertRaises(frappe.PermissionError):
			archive.archive_purge(self.ada.name, p["confirm_with"], p["token"])
		frappe.set_user("Administrator")
		with self.assertRaises(frappe.ValidationError):
			archive.preview(self.rita.name)  # a current resident
		with self.assertRaises(frappe.ValidationError):
			archive.archive_purge(self.ada.name, "yes please", p["token"])
		with self.assertRaises(frappe.ValidationError):
			archive.archive_purge(self.ada.name, p["confirm_with"], "not-the-token")
		self.assertEqual(self.uploads, {})  # nothing was exported or purged
		self.assertEqual(frappe.db.get_value("Contact", self.ada.name, "estate_anonymised"), 0)

	def test_export_comes_first_is_encrypted_and_readable_only_with_the_private_key(self):
		import pyrage

		result = self._purge()
		(key,) = self.uploads
		self.assertRegex(key, rf"^archive/former-residents/{today()[:4]}/FRID-\d+\.json\.age$")
		ciphertext = self.uploads[key]
		self.assertNotIn(b"my private message", ciphertext)
		self.assertNotIn(self.ada_phone.encode(), ciphertext)
		data = json.loads(pyrage.decrypt(ciphertext, [self.identity]))
		blob = json.dumps(data)
		for personal in ("Ada", self.ada_phone, self.ada_email, "my private message", "Visitor for Ada", "The gate is broken"):
			self.assertIn(personal, blob, personal)
		self.assertEqual(result["export"]["key"], key)

	def test_failed_or_unverified_export_means_nothing_is_purged(self):
		self.upload_patch.stop()
		purges_before = frappe.db.count("Resident Archive Log", {"action": "Purge"})
		with patch("estate_ops.retention.archive.upload_and_verify", side_effect=frappe.ValidationError("could not be verified")):
			with self.assertRaises(frappe.ValidationError):
				self._purge()
		self.upload_patch.start()
		self.assertEqual(frappe.db.get_value("Contact", self.ada.name, "first_name"), "Ada")
		self.assertEqual(len(self._codes()), 1)
		self.assertTrue(frappe.db.exists("User", self.user))
		self.assertEqual(frappe.db.count("Resident Archive Log", {"action": "Purge"}), purges_before)

	def test_flush_anonymises_everywhere_and_deletes_codes_logs_and_portal_user(self):
		result = self._purge()
		label = result["label"]
		self.assertRegex(label, r"^Former Resident #\d+$")
		self.assertFalse(frappe.db.exists("Contact", self.ada.name))  # the old name is gone from every link
		contact = frappe.get_doc("Contact", label)
		self.assertEqual((contact.first_name, contact.estate_anonymised, contact.estate_resident_status), ("Former Resident", 1, "Former Resident"))
		self.assertEqual((contact.phone_nos, contact.email_ids, contact.mobile_no, contact.email_id, contact.user), ([], [], None, None, None))
		self.assertEqual(self._codes(), [])
		self.assertEqual(frappe.get_all("WhatsApp Message Log", filters={"phone_number": self.ada_phone}), [])
		self.assertFalse(frappe.db.exists("User", self.user))
		issue = frappe.get_all("Issue", filters={"contact": label}, fields=["subject", "description"])[0]
		self.assertNotIn("gate", issue.subject.lower())
		self.assertFalse(issue.description)
		# nothing personal left anywhere in the contact tables
		leftovers = frappe.db.sql("select count(*) from `tabContact Phone` where parent = %s", label)[0][0]
		self.assertEqual(leftovers, 0)

	def test_shared_household_customer_is_left_alone(self):
		self._purge()
		self.assertEqual(frappe.db.get_value("Customer", self.customer.name, "customer_name"), "Rita Household")
		self.assertTrue(frappe.db.exists("Contact", self.rita.name))  # the primary resident is untouched

	def test_the_primary_residents_own_customer_and_books_are_anonymised_not_deleted(self):
		"""Submitted invoices/payments/GL entries are anonymised, never deleted."""
		from estate_ops.portal.archive import archive_occupant

		invoice = _make_invoice(self.company, self.customer.name)
		gl_before = frappe.db.sql("select count(*), sum(debit), sum(credit) from `tabGL Entry` where voucher_no = %s", invoice.name)[0]
		self.assertGreater(gl_before[0], 0)
		# Rita (primary, alone with her account once Ada and Sam have gone) moves out, then is purged
		set_estate_setting(self, self.company, enable_two_step_moveout=0)
		for who in (self.sam, self.rita):
			row = next(r for r in frappe.get_doc("Unit", self.unit.name).occupants if r.contact == who.name)
			archive_occupant(self.unit.name, row.name)
		result = self._purge(contact=self.rita.name)

		self.assertTrue(frappe.db.exists("Sales Invoice", invoice.name))  # not deleted
		self.assertEqual(frappe.db.get_value("Sales Invoice", invoice.name, "docstatus"), 1)
		self.assertEqual(frappe.db.get_value("Sales Invoice", invoice.name, "customer"), result["label"])
		self.assertEqual(frappe.db.get_value("Sales Invoice", invoice.name, "customer_name"), result["label"])
		self.assertNotIn("Rita", json.dumps(frappe.db.get_value("Sales Invoice", invoice.name, ["customer", "customer_name", "title", "address_display"])))
		gl_after = frappe.db.sql("select count(*), sum(debit), sum(credit) from `tabGL Entry` where voucher_no = %s", invoice.name)[0]
		self.assertEqual(gl_after, gl_before)  # the books still balance
		self.assertEqual(frappe.db.get_value("Customer", result["label"], "customer_name"), result["label"])
		self.assertFalse(frappe.db.exists("Customer", self.customer.name))

	def test_audit_log_records_export_then_purge_without_personal_data(self):
		result = self._purge()
		logs = frappe.get_all("Resident Archive Log", fields=["*"], order_by="creation asc")
		actions = [l.action for l in logs if l.archive_id == result["archive_id"]]
		self.assertEqual(actions, ["Export", "Purge"])
		for log in logs:
			self.assertEqual(log.performed_by, "Administrator")
			self.assertTrue(log.export_key.startswith("archive/former-residents/"))
			self.assertNotIn("Ada", json.dumps(log, default=str))
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc("Resident Archive Log", logs[0].name, force=1)

	def test_an_anonymised_person_cannot_be_purged_twice(self):
		from estate_ops.retention import archive

		result = self._purge()
		with self.assertRaises(frappe.ValidationError):
			archive.preview(result["label"])

	def test_early_purge_before_ten_years_uses_the_same_action(self):
		self.assertEqual(frappe.db.get_value("Contact", self.ada.name, "estate_retention_review_due"), 0)  # nowhere near 10 years
		self._purge()  # works all the same, after the preview


def _make_invoice(company, customer):
	for dt, vals in (("Item Group", {"item_group_name": "All Item Groups", "is_group": 1}), ("UOM", {"uom_name": "Nos"})):
		if not frappe.db.exists(dt, vals.get("item_group_name") or vals.get("uom_name")):
			frappe.get_doc({"doctype": dt, **vals}).insert(ignore_permissions=True)
	if not frappe.db.exists("Item", "Service charge"):
		frappe.get_doc({"doctype": "Item", "item_code": "Service charge", "item_name": "Service charge", "item_group": "All Item Groups", "is_stock_item": 0, "is_sales_item": 1, "stock_uom": "Nos"}).insert(ignore_permissions=True)  # explicit: in import mode Frappe sets no defaults
	income = frappe.db.get_value("Company", company, "default_income_account")
	invoice = frappe.get_doc(
		{
			"doctype": "Sales Invoice", "customer": customer, "company": company, "posting_date": today(), "due_date": today(),
			"currency": "NGN", "selling_price_list": "Standard Selling", "debit_to": frappe.db.get_value("Company", company, "default_receivable_account"),
			"items": [{"item_code": "Service charge", "qty": 1, "rate": 5000, "income_account": income}],
		}
	)
	invoice.insert(ignore_permissions=True)
	invoice.submit()
	return invoice
