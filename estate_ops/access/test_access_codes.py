"""Phase 3: access codes, household authorisation, the gate."""

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from estate_ops.access import gate, service
from estate_ops.utils.estate_test_fixtures import (
	add_occupant,
	make_company,
	make_contact,
	make_customer,
	make_unit,
	set_estate_setting,
	unique_phone,
)
from estate_ops.utils.address import unit_address
from estate_ops.whatsapp import commands


def send(contact, customer, text):
	"""What the resident sees: the first reply part for this WhatsApp text."""
	_label, parts = commands.dispatch(contact.name, customer.name, text)
	return parts[0]


class AccessTestBase(IntegrationTestCase):
	def setUp(self):
		self.company = make_company()
		self.customer = make_customer()
		self.primary_phone = unique_phone()
		self.primary = make_contact("Primary", self.primary_phone)
		self.unit = make_unit(self.company)
		add_occupant(
			self.unit, self.primary, self.customer,
			role="Primary Resident", can_generate_codes=1,
		)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def _second_occupant(self, **overrides):
		contact = make_contact("Second")
		flags = {"can_generate_codes": 1}
		flags.update(overrides)
		add_occupant(self.unit, contact, self.customer, **flags)
		return contact

	def _codes(self, **filters):
		return frappe.get_all("Access Code", filters={"unit": self.unit.name, **filters}, fields=["*"])

	def _user(self, role):
		email = f"{role.lower().replace(' ', '.')}.{frappe.generate_hash(length=6)}@gate-test.example"
		frappe.get_doc(
			{
				"doctype": "User", "email": email, "first_name": role, "send_welcome_email": 0,
				"user_type": "Website User" if role == "Security Gate" else "System User",
				"roles": [{"role": role}],
			}
		).insert(ignore_permissions=True)
		return email


class TestBareValidity(AccessTestBase):
	"""A number on its own at the end of CODE is the validity when the estate offers it."""

	OPTIONS = "15 min\n20 min\n1 hr\n6 hr\n1 day"

	def setUp(self):
		super().setUp()
		frappe.db.set_value("Estate Settings", self.company, {"standard_code_validity_options": self.OPTIONS, "standard_code_default_validity": "1 hr"})
		frappe.clear_document_cache("Estate Settings", self.company)

	def _made(self, text):
		send(self.primary, self.customer, text)
		code = frappe.get_all("Access Code", filters={"unit": self.unit.name}, fields=["visitor", "valid_from", "valid_to"], order_by="creation desc", limit=1)[0]
		return code.visitor, round((code.valid_to - code.valid_from).total_seconds() / 60)

	def test_minutes_and_hours_are_understood_without_a_unit(self):
		for text, visitor, minutes in (
			("CODE Olukayode 20", "Olukayode", 20), ("CODE Ada Obi 15", "Ada Obi", 15), ("CODE Musa 1", "Musa", 60),
			("CODE Musa 6", "Musa", 360), ("CODE Musa 20m", "Musa", 20),
		):
			self.assertEqual(self._made(text), (visitor, minutes), text)

	def test_help_states_the_estates_own_options_and_default(self):
		frappe.db.set_value("Estate Settings", self.company, {"standard_code_validity_options": "10 min\n1 hr\n1 day", "standard_code_default_validity": "10 min"})
		frappe.clear_document_cache("Estate Settings", self.company)
		self.assertIn("CODE <visitor> [10m|1h|1d] - visitor access code (single use, default 10m)", str(send(self.primary, self.customer, "HELP")))

	def test_a_number_that_is_not_offered_stays_part_of_the_name(self):
		self.assertEqual(self._made("CODE Contractor Team 45"), ("Contractor Team 45", 60))

	def test_a_number_that_could_be_either_is_asked_about(self):
		frappe.db.set_value("Estate Settings", self.company, "standard_code_validity_options", "6 min\n6 hr")
		frappe.clear_document_cache("Estate Settings", self.company)
		reply = str(send(self.primary, self.customer, "CODE Olukayode 6"))
		self.assertIn("Did you mean 6 minutes or 6 hours? Reply CODE Olukayode 6m or CODE Olukayode 6h.", reply)
		self.assertEqual(self._codes(), [])

	def test_a_number_alone_still_asks_for_the_name(self):
		self.assertIn("visitor's name", str(send(self.primary, self.customer, "CODE 20")))
		self.assertEqual(self._codes(), [])


class TestStandardCodes(AccessTestBase):
	def test_default_is_single_use_one_hour_six_digits(self):
		reply = send(self.primary, self.customer, "CODE John Smith")
		(code,) = self._codes()
		self.assertEqual(code.code_type, "Standard")
		self.assertEqual(code.max_uses, 1)
		self.assertEqual(code.visitor, "John Smith")
		self.assertRegex(code.code, r"^\d{6}$")
		minutes = (code.valid_to - code.valid_from).total_seconds() / 60
		self.assertEqual(round(minutes), 60)
		self.assertIn(code.code, reply)
		self.assertIn("one entry only", reply)

	def test_all_presets_accepted_and_others_refused(self):
		for token, minutes in (("15m", 15), ("20m", 20), ("1h", 60), ("6h", 360), ("1d", 1440)):
			send(self.primary, self.customer, f"CODE Guest {token}")
			newest = self._codes()[0] if len(self._codes()) == 1 else max(self._codes(), key=lambda c: c.creation)
			self.assertEqual(round((newest.valid_to - newest.valid_from).total_seconds() / 60), minutes, token)
		before = len(self._codes())
		reply = send(self.primary, self.customer, "CODE Guest 2h")
		self.assertIn("Standard codes can be valid for", reply)
		self.assertEqual(len(self._codes()), before)

	def test_visitor_required(self):
		self.assertIn("visitor's name", send(self.primary, self.customer, "CODE"))
		self.assertIn("visitor's name", send(self.primary, self.customer, "CODE 6h"))
		self.assertEqual(self._codes(), [])

	def test_no_daily_cap(self):
		for i in range(8):
			send(self.primary, self.customer, f"CODE Visitor{i}")
		self.assertEqual(len(self._codes()), 8)

	def test_single_use_then_used(self):
		send(self.primary, self.customer, "CODE John")
		code = self._codes()[0].code
		guard = self._user("Security Gate")
		frappe.set_user(guard)
		first = gate.check_in(code, gate="Main")
		self.assertTrue(first["ok"])
		self.assertEqual(first["status"], "Used")
		second = gate.check_in(code)
		self.assertFalse(second["ok"])
		self.assertEqual(second["error"], "already used")
		self.assertEqual(gate.lookup(code)["reason"], "already used")

	def test_standard_ignores_headcount_above_one(self):
		send(self.primary, self.customer, "CODE John")
		frappe.set_user(self._user("Security Gate"))
		result = gate.check_in(self._codes()[0].code, headcount=5)
		self.assertEqual(result["admitted"], 1)

	def test_expiry_enforced_at_verification_time(self):
		send(self.primary, self.customer, "CODE John")
		code = self._codes()[0]
		frappe.db.set_value("Access Code", code.name, "valid_to", add_to_date(now_datetime(), minutes=-1))
		frappe.set_user(self._user("Security Gate"))
		self.assertEqual(gate.lookup(code.code)["reason"], "expired")
		self.assertEqual(frappe.db.get_value("Access Code", code.name, "status"), "Expired")
		self.assertFalse(gate.check_in(code.code)["ok"])

	def test_scheduled_job_expires_old_codes(self):
		send(self.primary, self.customer, "CODE John")
		code = self._codes()[0]
		frappe.db.set_value("Access Code", code.name, "valid_to", add_to_date(now_datetime(), minutes=-1))
		service.expire_codes()
		self.assertEqual(frappe.db.get_value("Access Code", code.name, "status"), "Expired")


class TestEligibility(AccessTestBase):
	def test_needs_can_generate_codes(self):
		second = self._second_occupant(can_generate_codes=0)
		self.assertIn("not authorised to generate access codes", send(second, self.customer, "CODE X"))
		self.assertEqual(self._codes(), [])

	def test_needs_whatsapp_verified(self):
		second = self._second_occupant(whatsapp_verified=0)
		self.assertIn("not authorised", service.refusal_for_standard(service.get_occupancy(second.name, self.customer.name)))

	def test_suspended_household_cannot_generate(self):
		frappe.db.set_value("Customer", self.customer.name, "estate_status_override", "Force Suspended")
		reply = send(self.primary, self.customer, "CODE John")
		self.assertIn("suspended", reply)
		self.assertEqual(self._codes(), [])
		unit = frappe.get_doc("Unit", self.unit.name)
		unit.occupants[0].can_generate_special_codes = 1
		unit.save()
		self.assertIn("suspended", send(self.primary, self.customer, "SPECIAL X 2 1d"))
		self.assertEqual(self._codes(), [])

	def test_moved_out_requester_cannot_generate(self):
		second = self._second_occupant(active_to=frappe.utils.add_days(frappe.utils.today(), -1))
		self.assertIsNone(service.get_occupancy(second.name, self.customer.name))


class TestSpecialCodes(AccessTestBase):
	def test_only_granted_occupants(self):
		reply = send(self.primary, self.customer, "SPECIAL Plumbers 4 3d")
		self.assertEqual(reply, "You're not authorised for special codes. Contact the estate manager.")
		self.assertEqual(self._codes(), [])

	def _grant(self, contact):
		unit = frappe.get_doc("Unit", self.unit.name)
		for row in unit.occupants:
			if row.contact == contact.name:
				row.can_generate_special_codes = 1
		unit.save()  # Administrator == manager

	def test_granted_occupant_gets_special_code(self):
		self._grant(self.primary)
		reply = send(self.primary, self.customer, "SPECIAL Plumbers 4 3d")
		(code,) = self._codes()
		self.assertEqual((code.code_type, code.max_uses), ("Special", 4))
		self.assertEqual(round((code.valid_to - code.valid_from).total_seconds() / 86400), 3)
		self.assertIn("4 of 4 uses remaining", reply)

	def test_bounds(self):
		self._grant(self.primary)
		self.assertIn("between 1 and 12", send(self.primary, self.customer, "SPECIAL X 0 1d"))
		self.assertIn("between 1 and 12", send(self.primary, self.customer, "SPECIAL X 13 1d"))
		self.assertIn("at most 10 days", send(self.primary, self.customer, "SPECIAL X 2 11d"))
		self.assertIn("Usage", send(self.primary, self.customer, "SPECIAL X"))
		self.assertEqual(self._codes(), [])
		send(self.primary, self.customer, "SPECIAL Max 12 10d")
		self.assertEqual(len(self._codes()), 1)

	def test_controller_enforces_bounds_for_desk_created_codes_too(self):
		for kwargs in ({"max_uses": 13, "days": 1}, {"max_uses": 2, "days": 11}):
			with self.assertRaises(frappe.ValidationError):
				service.create_code(
					self.unit.name, "x", "Special", kwargs["days"] * 1440, kwargs["max_uses"], issued_by="Administrator"
				)
		with self.assertRaises(frappe.ValidationError):
			service.create_code(self.unit.name, "x", "Standard", 2 * 1440)

	def test_special_headcount_all_at_once_or_one_at_a_time(self):
		code = service.create_code(self.unit.name, "Plumbers", "Special", 3 * 1440, 4, issued_by="Administrator")
		frappe.set_user(self._user("Security Gate"))
		self.assertEqual(gate.lookup(code.code)["uses_remaining"], 4)
		self.assertTrue(gate.check_in(code.code, headcount=1)["ok"])  # one returns...
		r = gate.check_in(code.code, headcount=4)  # ...group of 4 is too many now
		self.assertFalse(r["ok"])
		self.assertIn("more than the 3 use(s) remaining", r["error"])
		self.assertEqual(gate.lookup(code.code)["uses_remaining"], 3)
		r = gate.check_in(code.code, headcount=3)  # group of 3 together: exactly the rest
		self.assertTrue(r["ok"])
		self.assertEqual(r["status"], "Used")
		self.assertEqual(r["uses_remaining"], 0)
		self.assertFalse(gate.check_in(code.code)["ok"])
		doc = frappe.get_doc("Access Code", code.name)
		self.assertEqual([u.headcount for u in doc.uses], [1, 3])
		self.assertEqual(doc.uses[0].guard, frappe.session.user)

	def test_headcount_zero_refused(self):
		code = service.create_code(self.unit.name, "G", "Special", 1440, 3, issued_by="Administrator")
		frappe.set_user(self._user("Security Gate"))
		self.assertFalse(gate.check_in(code.code, headcount=0)["ok"])

	def test_revoking_special_right_cancels_only_special_codes(self):
		self._grant(self.primary)
		send(self.primary, self.customer, "SPECIAL Plumbers 4 3d")
		send(self.primary, self.customer, "CODE John")
		unit = frappe.get_doc("Unit", self.unit.name)
		for row in unit.occupants:
			row.can_generate_special_codes = 0
		unit.save()
		by_type = {c.code_type: c.status for c in self._codes()}
		self.assertEqual(by_type, {"Special": "Cancelled", "Standard": "Active"})


class TestHouseholdAuthorisation(AccessTestBase):
	def test_primary_adds_requester(self):
		phone = unique_phone()
		reply = send(self.primary, self.customer, f"ADD {phone} Ada Okafor")
		self.assertIn("Done. Ask Ada Okafor to send HELP", reply)
		unit = frappe.get_doc("Unit", self.unit.name)
		row = [r for r in unit.occupants if r.contact != self.primary.name][0]
		self.assertEqual((row.role, row.is_primary, row.can_generate_codes, row.whatsapp_verified), ("Household", 0, 1, 0))
		self.assertEqual(row.authorised_by, self.primary.name)
		self.assertIsNotNone(row.authorised_on)
		self.assertEqual(row.customer, self.customer.name)

	def test_limit_of_three_authorised_users(self):
		send(self.primary, self.customer, f"ADD {unique_phone()} One")
		send(self.primary, self.customer, f"ADD {unique_phone()} Two")  # primary + 2 = 3
		reply = send(self.primary, self.customer, f"ADD {unique_phone()} Three")
		self.assertEqual(reply, "This household already has 3 authorised users. Remove one first.")
		unit = frappe.get_doc("Unit", self.unit.name)
		self.assertEqual(len([r for r in unit.occupants if r.can_generate_codes]), 3)

	def test_only_primary_can_add_or_remove(self):
		second = self._second_occupant()
		for text in (f"ADD {unique_phone()} Zed", f"REMOVE {unique_phone()}"):
			self.assertEqual(send(second, self.customer, text), "Only the primary resident, Primary, can view or manage household members.")

	def test_cannot_add_a_number_already_registered(self):
		other = make_contact("Neighbour")
		other_unit = make_unit(self.company)
		add_occupant(other_unit, other, make_customer("Neighbour Household"))
		mobile = frappe.db.get_value("Contact", other.name, "mobile_no")
		reply = send(self.primary, self.customer, f"ADD {mobile} Someone")
		self.assertIn("already registered", reply)
		self.assertNotIn("Neighbour", reply)

	def test_add_usage(self):
		self.assertIn("Usage: ADD", send(self.primary, self.customer, "ADD"))
		self.assertIn("Usage: ADD", send(self.primary, self.customer, "ADD 0803"))

	def test_remove_cancels_codes_immediately_and_ends_household_membership(self):
		second = self._second_occupant()
		mobile = frappe.db.get_value("Contact", second.name, "mobile_no")
		send(second, self.customer, "CODE Friend")
		self.assertEqual(self._codes()[0].status, "Active")
		self.assertIn("Reply YES to confirm", send(self.primary, self.customer, f"REMOVE {mobile}"))
		self.assertEqual(self._codes()[0].status, "Active")  # nothing happens until YES
		reply = send(self.primary, self.customer, "YES")
		self.assertIn("Removed Second", reply)
		self.assertEqual(self._codes()[0].status, "Cancelled")
		self.assertIsNone(service.get_occupancy(second.name, self.customer.name))  # no longer active
		self.assertIn("couldn't find", send(self.primary, self.customer, f"REMOVE {mobile}"))

	def test_cannot_remove_self_or_primary(self):
		self.assertIn("estate office", send(self.primary, self.customer, f"REMOVE {self.primary_phone}"))

	def test_move_out_cancels_unused_codes(self):
		from estate_ops.portal.archive import archive_occupant

		second = self._second_occupant()
		send(second, self.customer, "CODE Friend")
		row = [r for r in frappe.get_doc("Unit", self.unit.name).occupants if r.contact == second.name][0]
		set_estate_setting(self, self.unit.company, enable_two_step_moveout=0)
		archive_occupant(self.unit.name, row.name)
		self.assertEqual(self._codes()[0].status, "Cancelled")


class TestHelpIsEligibilityAware(AccessTestBase):
	def _help(self, contact):
		return send(contact, self.customer, "HELP")

	def test_primary_sees_code_codes_add_remove_but_not_special(self):
		text = self._help(self.primary)
		for word in ("CODE <visitor>", "CODES", "ADD <phone>", "REMOVE <number>"):
			self.assertIn(word, text)
		self.assertNotIn("SPECIAL", text)

	def test_special_shown_only_with_the_right(self):
		unit = frappe.get_doc("Unit", self.unit.name)
		unit.occupants[0].can_generate_special_codes = 1
		unit.save()
		self.assertIn("SPECIAL", self._help(self.primary))

	def test_non_requester_sees_none_of_the_phase3_commands(self):
		second = self._second_occupant(can_generate_codes=0)
		text = self._help(second)
		for word in ("CODE", "SPECIAL", "ADD", "REMOVE"):
			self.assertNotIn(word, text)
		self.assertNotIn("REPORT <description>", text)  # Household and Staff are codes-only
		self.assertNotIn("BALANCE", text)  # billing is the primary resident's

	def test_non_primary_requester_sees_code_but_not_add_remove(self):
		second = self._second_occupant()
		text = self._help(second)
		self.assertIn("CODE <visitor>", text)
		self.assertNotIn("ADD <phone>", text)
		self.assertNotIn("REMOVE", text)

	def test_suspended_household_loses_code_commands(self):
		frappe.db.set_value("Customer", self.customer.name, "estate_status_override", "Force Suspended")
		self.assertNotIn("CODE <visitor>", self._help(self.primary))


class TestGate(AccessTestBase):
	def test_only_gate_staff_roles_can_use_the_endpoints(self):
		code = service.create_code(self.unit.name, "V", issued_by="Administrator")
		frappe.set_user(self._user("Estate Accountant"))
		with self.assertRaises(frappe.PermissionError):
			gate.lookup(code.code)
		with self.assertRaises(frappe.PermissionError):
			gate.check_in(code.code)
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			gate.lookup(code.code)

	def test_security_gate_role_works_and_sees_only_what_it_should(self):
		code = service.create_code(self.unit.name, "Delivery rider", requested_by=self.primary.name)
		frappe.set_user(self._user("Security Gate"))
		result = gate.lookup(code.code)
		self.assertTrue(result["valid"])
		self.assertEqual((result["visitor"], result["unit"], result["type"]), ("Delivery rider", unit_address(self.unit.name), "Standard"))
		self.assertIn("time_left", result)
		self.assertEqual(result["uses_remaining"], 1)
		blob = repr(result)
		self.assertNotIn(self.primary.name, blob)  # nothing about the resident
		self.assertNotIn(self.customer.name, blob)

	def test_unknown_and_malformed_codes(self):
		frappe.set_user(self._user("Security Gate"))
		for bad in ("000000", "12345", "abcdef", ""):
			self.assertFalse(gate.lookup(bad)["found"], bad)

	def test_guard_can_not_reach_access_code_doctype_directly(self):
		code = service.create_code(self.unit.name, "V", issued_by="Administrator")
		frappe.set_user(self._user("Security Gate"))
		self.assertFalse(frappe.has_permission("Access Code", "read", code.name))

	def test_cancelled_code_reports_cancelled(self):
		code = service.create_code(self.unit.name, "V", issued_by="Administrator")
		service.cancel_codes(code.requested_by or "none", "x")  # no-op: no requester
		frappe.db.set_value("Access Code", code.name, "status", "Cancelled")
		frappe.set_user(self._user("Security Gate"))
		self.assertEqual(gate.lookup(code.code)["reason"], "cancelled")

	def test_staff_can_issue_special_codes_directly(self):
		frappe.set_user(self._user("Estate Office"))
		result = service.issue_code_as_staff(self.unit.name, "Event caterers", "Special", "2d", 6)
		self.assertEqual(result["max_uses"], 6)
		self.assertRegex(result["code"], r"^\d{6}$")
		frappe.set_user(self._user("Estate Accountant"))
		with self.assertRaises(frappe.PermissionError):
			service.issue_code_as_staff(self.unit.name, "x")
