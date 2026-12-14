"""Decision 43: a building is owned as a whole, or its units are owned individually, never both."""

import frappe

from estate_ops.billing.monthly import OCCUPANT, OWNER
from estate_ops.estate_ops.report.ownership_conflicts import ownership_conflicts
from estate_ops.payments import sessions
from estate_ops.payments.test_payments import Base
from estate_ops.portal import landlord, moveout, onboarding
from estate_ops.utils import billing, ownership
from estate_ops.utils.estate_test_fixtures import add_occupant, make_contact, make_customer, make_unit, unique_phone
from estate_ops.utils.role_users import as_user
from estate_ops.whatsapp.contacts import owner_record


class OwnershipBase(Base):
	def setUp(self):
		super().setUp()
		tag = frappe.generate_hash(length=6)
		self.owner = make_customer(f"Whole owner {tag}")
		self.phone = unique_phone()
		self.owner_contact = make_contact("Whole", self.phone)
		self.owner_contact.append("links", {"link_doctype": "Customer", "link_name": self.owner.name})
		self.owner_contact.save(ignore_permissions=True)

	def flats(self, n, building_type="Flats"):
		first = make_unit(self.company, unit_type="Flat", building_type=building_type)
		return first.building, [first] + [make_unit(self.company, unit_type="Flat", building_type=building_type, building=first.building) for _ in range(n - 1)]

	def own_building(self, building):
		doc = frappe.get_doc("Building", building)
		doc.owner_customer, doc.owner_contact = self.owner.name, self.owner_contact.name
		doc.save(ignore_permissions=True)
		return doc

	def own_unit(self, unit, customer=None, contact=None):
		doc = frappe.get_doc("Unit", unit.name)
		doc.owner_customer, doc.owner_contact = (customer or self.owner).name, (contact or self.owner_contact).name
		doc.save(ignore_permissions=True)
		return doc

	def tenant(self, unit):
		customer = make_customer(f"Tenant {frappe.generate_hash(length=6)}")
		add_occupant(frappe.get_doc("Unit", unit.name), make_contact("Tenant", unique_phone()), customer, role="Primary Resident", is_primary=1)
		return customer


class TestWholeBuildingOwner(OwnershipBase):
	"""The owner lives in one flat of their own building; the others are let."""

	def setUp(self):
		super().setUp()
		self.building, (self.home, self.let, self.other) = self.flats(3)
		self.tenants = [self.tenant(self.let), self.tenant(self.other)]
		self.own_building(self.building)
		add_occupant(frappe.get_doc("Unit", self.home.name), self.owner_contact, self.owner, role="Primary Resident", is_primary=1)
		self.all = {self.home.name, self.let.name, self.other.name}

	def test_every_unit_is_the_building_owners_and_records_no_owner_of_its_own(self):
		for name in self.all:
			self.assertEqual(ownership.effective_owner(name), (self.owner.name, self.owner_contact.name))
			self.assertEqual(billing.owner_customer(name), self.owner.name)
			self.assertFalse(frappe.db.get_value("Unit", name, "owner_customer"))
		self.assertEqual(set(sessions.units_of(self.owner.name)), self.all)
		self.assertEqual(sessions.units_of(self.tenants[0].name), [self.let.name])

	def test_their_own_flat_is_owner_occupied_and_the_others_are_let(self):
		self.assertEqual({n: frappe.db.get_value("Unit", n, "owner_occupied") for n in self.all}, {self.home.name: 1, self.let.name: 0, self.other.name: 0})
		self.assertEqual((billing.billed_customer(self.let.name, OCCUPANT), billing.billed_customer(self.let.name, OWNER)), (self.tenants[0].name, self.owner.name))
		self.assertEqual((billing.billed_customer(self.home.name, OCCUPANT), billing.billed_customer(self.home.name, OWNER)), (self.owner.name, self.owner.name))

	def test_landlord_clearance_skips_their_own_flat_only(self):
		self.settings(enable_two_step_moveout=1, enable_landlord_portal=1, enable_landlord_clearance=1, lifecycle_change_reason="Test")
		self.assertEqual(moveout.clearance_for(frappe.get_doc("Unit", self.home.name), True), (moveout.CLEARED, "Owner-occupier"))
		self.assertEqual(moveout.clearance_for(frappe.get_doc("Unit", self.let.name), True)[0], moveout.AWAITING)

	def test_my_properties_and_whatsapp_list_every_unit(self):
		self.settings(enable_landlord_portal=1, lifecycle_change_reason="Test")
		self.assertEqual({r.unit for r in landlord.owned_units(self.owner_contact.name)}, self.all)
		self.assertEqual(set(owner_record(self.owner_contact.name).units), self.all)

	def test_a_unit_cannot_be_given_its_own_owner(self):
		other = make_customer(f"Other {frappe.generate_hash(length=6)}")
		for in_import in (False, True):
			frappe.flags.in_import = in_import
			self.addCleanup(frappe.flags.pop, "in_import", None)
			with self.assertRaisesRegex(frappe.ValidationError, "owned as a whole"):
				self.own_unit(self.let, other, make_contact("Other", unique_phone()))

	def test_convert_to_unit_ownership_changes_nobodys_ownership(self):
		with self.assertRaises(frappe.ValidationError):
			ownership.convert_to_unit_ownership(self.building, "  ")
		with as_user(self.user("Estate Office")), self.assertRaises(frappe.PermissionError):
			ownership.convert_to_unit_ownership(self.building, "Sale")
		occupied = {n: frappe.db.get_value("Unit", n, "owner_occupied") for n in self.all}
		self.assertEqual(set(ownership.convert_to_unit_ownership(self.building, "The flats are being sold")), self.all)
		self.assertFalse(ownership.building_has_owner(self.building))
		for name in self.all:
			self.assertEqual(frappe.db.get_value("Unit", name, "owner_customer"), self.owner.name)
			self.assertEqual(ownership.effective_owner(name)[0], self.owner.name)
		self.assertEqual({n: frappe.db.get_value("Unit", n, "owner_occupied") for n in self.all}, occupied)
		log = frappe.get_all("Staff Action Log", filters={"reference_doctype": "Building", "reference_name": self.building}, fields=["detail"])
		self.assertIn("The flats are being sold", log[0].detail)

	def test_onboarding_the_owner_into_their_own_flat_keeps_their_record(self):
		spare = make_unit(self.company, unit_type="Flat", building_type="Flats", building=self.building)
		made = onboarding.onboard_resident(spare.name, "Whole", "Owner", self.phone, "Primary Resident")
		self.assertEqual(made, {"customer": self.owner.name, "contact": self.owner_contact.name})
		self.assertEqual(frappe.db.get_value("Unit", spare.name, "owner_occupied"), 1)


class TestUnitsOwnedSeparately(OwnershipBase):
	def setUp(self):
		super().setUp()
		self.building, (self.mine, self.unowned) = self.flats(2)
		self.own_unit(self.mine)

	def test_a_unit_without_an_owner_has_none(self):
		self.assertEqual(ownership.effective_owner(self.unowned.name), (None, None))
		self.assertIsNone(billing.owner_customer(self.unowned.name))
		self.assertEqual(sessions.units_of(self.owner.name), [self.mine.name])
		self.tenant(self.unowned)
		self.assertIsNone(billing.billed_customer(self.unowned.name, OWNER))

	def test_the_building_cannot_be_given_an_owner(self):
		for in_import in (False, True):
			frappe.flags.in_import = in_import
			self.addCleanup(frappe.flags.pop, "in_import", None)
			with self.assertRaisesRegex(frappe.ValidationError, "owned individually"):
				self.own_building(self.building)
		bulk = frappe.get_doc("Building", self.building)
		bulk.owner_first_name, bulk.owner_whatsapp = "Bulk", unique_phone()
		with self.assertRaisesRegex(frappe.ValidationError, "owned individually"):
			bulk.save(ignore_permissions=True)

	def test_a_single_unit_building_takes_no_building_owner(self):
		for building_type in ("Flats", "Standalone"):
			building = make_unit(self.company, unit_type="Flat" if building_type == "Flats" else "Standalone", building_type=building_type).building
			with self.assertRaisesRegex(frappe.ValidationError, "single-unit"):
				self.own_building(building)


class TestOwnershipConflicts(OwnershipBase):
	def test_old_data_is_listed_and_does_not_block_other_saves(self):
		building, (mine, spare) = self.flats(2)
		self.own_unit(mine)
		frappe.db.set_value("Building", building, {"owner_customer": self.owner.name, "owner_contact": self.owner_contact.name})
		rows = {r["building"]: r for r in ownership_conflicts.execute()[1]}
		self.assertEqual(rows[building]["units"], mine.name)
		self.assertEqual(ownership.effective_owner(spare.name), (None, None))
		unit = frappe.get_doc("Unit", mine.name)
		unit.unit_label = "Flat 1"
		unit.save(ignore_permissions=True)
		doc = frappe.get_doc("Building", building)
		doc.display_name = "Renamed"
		doc.save(ignore_permissions=True)
		frappe.db.set_value("Building", building, {"owner_customer": None, "owner_contact": None})
		self.assertNotIn(building, {r["building"] for r in ownership_conflicts.execute()[1]})
