"""WhatsApp USERS / LIST: who is in the household."""

import frappe
from frappe.utils import add_days, today

from estate_ops.access import household
from estate_ops.access.test_access_codes import AccessTestBase, send
from estate_ops.utils.estate_test_fixtures import add_occupant, make_contact, unique_phone


class TestMaskPhone(AccessTestBase):
	def test_masking(self):
		self.assertEqual(household.mask_phone("08031113624"), "0803•••3624")
		self.assertEqual(household.mask_phone("+234 803 111 3624"), "0803•••3624")
		self.assertEqual(household.mask_phone("2348031113624"), "0803•••3624")
		self.assertEqual(household.mask_phone("0803111362"), "0803••1362")  # 10 digits: still only 4+4 shown
		self.assertEqual(household.mask_phone("12345"), "•••••")
		self.assertEqual(household.mask_phone(""), "-")
		self.assertNotIn("1113", household.mask_phone("08031113624"))


class TestUsersCommand(AccessTestBase):
	def setUp(self):
		super().setUp()
		# Fixed, recognisable numbers so masking can be asserted exactly.
		frappe.db.set_value("Contact Phone", {"parent": self.primary.name}, "phone", "08031113624")
		frappe.db.set_value("Contact", self.primary.name, "mobile_no", "08031113624")
		self.member = make_contact("Ada Member", "08092225555")
		unit = frappe.get_doc("Unit", self.unit.name)
		add_occupant(
			unit, self.member, self.customer,
			role="Household", can_generate_codes=1, can_generate_special_codes=0, whatsapp_verified=1,
			active_from=add_days(today(), -3), authorised_on=f"{add_days(today(), -2)} 09:00:00",
		)
		self.mute = make_contact("Bola Nocodes", "07011110000")
		add_occupant(
			unit, self.mute, self.customer,
			role="Staff", can_generate_codes=0, whatsapp_verified=0, active_from=add_days(today(), -10),
		)

	def test_primary_sees_everyone_with_all_fields(self):
		text = send(self.primary, self.customer, "USERS")
		lines = text.splitlines()
		self.assertEqual(lines[0], f"Household members - {self.unit.name}")
		self.assertEqual(lines[1], "2 of 3 authorised to request codes")  # primary + Ada; Bola can't request
		for needle in ("Primary (Owner)", "Ada Member (Household)", "Bola Nocodes (Staff)"):
			self.assertIn(needle, text)
		self.assertIn("0803•••3624", text)
		self.assertIn("0809•••5555", text)
		self.assertIn("0701•••0000", text)
		for raw in ("08031113624", "08092225555", "07011110000", "1113624", "9222555"):
			self.assertNotIn(raw, text)
		# Ada's block, field by field.
		ada = text[text.index("Ada Member") : text.index("Bola Nocodes")]
		for expected in (
			"Primary: No", "WhatsApp verified: Yes", "Can request codes: Yes", "Special-code right: No",
			f"Added: {frappe.utils.format_date(add_days(today(), -2), 'd MMM yyyy')}",
		):
			self.assertIn(expected, ada)
		bola = text[text.index("Bola Nocodes") :]
		for expected in ("Primary: No", "WhatsApp verified: No", "Can request codes: No", "Special-code right: No"):
			self.assertIn(expected, bola)
		primary_block = text[text.index("Primary (Owner)") : text.index("Ada Member")]
		self.assertIn("Primary: Yes", primary_block)
		self.assertTrue(text.rstrip().endswith("To remove someone: REMOVE <number> (e.g. REMOVE 2). To add: ADD <phone> <name>"))

	def test_special_code_right_is_shown(self):
		unit = frappe.get_doc("Unit", self.unit.name)
		for row in unit.occupants:
			if row.contact == self.member.name:
				row.can_generate_special_codes = 1
		unit.save()
		text = send(self.primary, self.customer, "USERS")
		ada = text[text.index("Ada Member") : text.index("Bola Nocodes")]
		self.assertIn("Special-code right: Yes", ada)

	def test_non_primary_sees_only_their_own_entry_and_who_the_primary_is(self):
		text = send(self.member, self.customer, "USERS")
		self.assertIn("Ada Member (Household)", text)
		self.assertIn("0809•••5555", text)
		self.assertIn("Primary occupant: Primary", text)
		self.assertIn("Only the primary occupant can ADD or REMOVE people.", text)
		for hidden in ("Bola Nocodes", "0701", "0803", "authorised to request codes", "To remove someone", "REMOVE <number>"):
			self.assertNotIn(hidden, text)
		self.assertEqual(text.count("Primary:"), 1)  # exactly one member block

	def test_active_members_only(self):
		unit = frappe.get_doc("Unit", self.unit.name)
		for row in unit.occupants:
			if row.contact == self.member.name:
				row.active_to = add_days(today(), -1)  # moved out / removed
				row.can_generate_codes = 0
		unit.save()
		text = send(self.primary, self.customer, "USERS")
		self.assertNotIn("Ada Member", text)
		self.assertIn("1 of 3 authorised", text)
		self.assertIn("Bola Nocodes", text)
		self.assertIn("Bola Nocodes", send(self.primary, self.customer, "LIST"))
		# a former member gets nothing about the household
		self.assertIsNone(__import__("estate_ops.access.service", fromlist=["x"]).get_occupancy(self.member.name, self.customer.name))

	def test_count_tracks_add_and_remove(self):
		self.assertIn("2 of 3 authorised", send(self.primary, self.customer, "USERS"))
		send(self.primary, self.customer, f"ADD {unique_phone()} Newcomer One")  # fresh number: add_requester commits, so a fixed one would collide across runs
		text = send(self.primary, self.customer, "USERS")
		self.assertIn("3 of 3 authorised", text)
		self.assertIn("Newcomer One", text)
		self.assertIn("WhatsApp verified: No", text[text.index("Newcomer One") :])
		send(self.primary, self.customer, "REMOVE 08092225555")
		self.assertIn("Removed Ada Member", send(self.primary, self.customer, "YES"))
		text = send(self.primary, self.customer, "USERS")
		self.assertIn("2 of 3 authorised", text)
		self.assertNotIn("Ada Member", text)

	def test_limit_comes_from_estate_settings(self):
		frappe.get_doc({"doctype": "Estate Settings", "company": self.company, "max_code_requesters_per_unit": 5}).insert(
			ignore_permissions=True
		) if not frappe.db.exists("Estate Settings", self.company) else frappe.db.set_value(
			"Estate Settings", self.company, "max_code_requesters_per_unit", 5
		)
		self.assertIn("2 of 5 authorised", send(self.primary, self.customer, "USERS"))

	def test_command_aliases_and_menu_number(self):
		from estate_ops.whatsapp import commands

		expected = send(self.primary, self.customer, "USERS")
		for text in ("list", "Users", "15"):
			label, parts = commands.dispatch(self.primary.name, self.customer.name, text)
			self.assertEqual(parts[0], expected, text)
		self.assertEqual(commands.dispatch(self.primary.name, self.customer.name, "LIST")[0], "15 USERS")

	def test_help_lists_users_for_everyone_who_can_use_it(self):
		self.assertIn("USERS", send(self.primary, self.customer, "HELP"))
		self.assertIn("USERS", send(self.member, self.customer, "HELP"))
