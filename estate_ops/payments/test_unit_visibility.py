"""Who sees which unit: the occupant, and the recorded owner of that very unit. A block of flats with one name written
against the Building, and other people owning flats in it, must never show that person the other flats."""

from unittest.mock import patch

import frappe

from estate_ops.payments import gateway, sessions
from estate_ops.payments import portal as pay_portal
from estate_ops.payments.test_payments import Base, first_of
from estate_ops.portal import landlord, paylink
from estate_ops.utils.estate_test_fixtures import add_occupant, make_contact, make_customer, make_invoice, make_unit, unique_phone
from estate_ops.whatsapp.contacts import owner_record


class TestUnitVisibility(Base):
	def setUp(self):
		super().setUp()
		tag = frappe.generate_hash(length=6)
		self.owner = make_customer(f"Block owner {tag}")
		self.owner_contact = make_contact("Block owner", unique_phone())
		self.other = make_customer(f"Flat owner {tag}")
		self.other_contact = make_contact("Flat owner", unique_phone())
		self.tenant = make_customer(f"Neighbour {tag}")

		self.mine = make_unit(self.company, unit_type="Flat", building_type="Flats")
		self.building = self.mine.building
		add_occupant(self.mine, self.owner_contact, self.owner, role="Primary Resident", is_primary=1)
		# theirs: own owner and occupant; no_contact: own owner with no contact; unrecorded: no owner of its own
		# (the building owner beside unit owners is old data: decision 43 refuses it now)
		self.theirs, self.no_contact, self.unrecorded = [
			make_unit(self.company, unit_type="Flat", building_type="Flats", building=self.building) for _ in range(3)]
		add_occupant(self.theirs, make_contact("Neighbour", unique_phone()), self.tenant, role="Primary Resident", is_primary=1)
		frappe.db.set_value("Building", self.building, {"owner_customer": self.owner.name, "owner_contact": self.owner_contact.name})
		for unit, customer, contact in (
			(self.mine, self.owner.name, self.owner_contact.name),
			(self.theirs, self.other.name, self.other_contact.name),
			(self.no_contact, self.other.name, None),
			(self.unrecorded, None, None),
		):
			frappe.db.set_value("Unit", unit.name, {"owner_customer": customer, "owner_contact": contact})
		self.allowed = {self.mine.name}  # a unit with no owner recorded has none: nothing is inherited
		for unit, customer in ((self.mine, self.owner), (self.theirs, self.tenant)):
			make_invoice(self.company, customer.name, unit.name, first_of(1), 5000)

	def test_a_multi_unit_buildings_other_units_are_never_listed(self):
		self.assertEqual(set(sessions.units_of(self.owner.name)), self.allowed)
		with patch.object(gateway, "availability", return_value={"available": True, "mode": "Demo", "banner": None, "account": self.account.name}):
			for token in (None, paylink.make_token(self.owner.name)):
				listed = {u["unit"] for u in pay_portal.page_state(self.owner.name, token)["units"]}
				self.assertIn(self.mine.name, listed)
				self.assertLessEqual(listed, self.allowed)

	def test_the_others_see_their_own_units_only(self):
		self.assertEqual(sessions.units_of(self.tenant.name), [self.theirs.name])
		self.assertEqual(set(sessions.units_of(self.other.name)), {self.theirs.name, self.no_contact.name})

	def test_a_pay_link_cannot_be_turned_to_another_unit(self):
		token = paylink.make_token(self.owner.name)
		frappe.set_user("Guest")
		for unit in (self.theirs, self.no_contact):
			with self.assertRaises(frappe.PermissionError):
				pay_portal.quote(unit.name, "everything", token=token)
			with self.assertRaises(frappe.PermissionError):
				sessions.start_session(self.owner.name, unit.name, "everything")

	def test_landlord_lists_leave_the_other_units_out(self):
		self.assertEqual(set(owner_record(self.owner_contact.name).units), self.allowed)
		self.settings(enable_landlord_portal=1, lifecycle_change_reason="Test")
		self.assertEqual({r.unit for r in landlord.owned_units(self.owner_contact.name)}, self.allowed)
