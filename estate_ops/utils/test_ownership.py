"""Decision 43: a building is owned as a whole, or its units are owned individually, never both."""

import frappe

from estate_ops.billing import monthly
from estate_ops.billing.monthly import OCCUPANT, OWNER
from estate_ops.estate_ops.report.ownership_conflicts import ownership_conflicts
from estate_ops.payments import sessions
from estate_ops.payments.test_payments import Base
from estate_ops.portal import landlord, moveout, onboarding
from estate_ops.utils import billing, ownership
from estate_ops.utils.address import WILLCROWN_BLOCK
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


class TestSingleUnit(OwnershipBase):
	"""Whoever owns a single-unit building owns the unit; the unit records no owner."""

	def house(self):
		return make_unit(self.company, unit_type="Standalone", building_type="Standalone")

	def test_the_owner_is_recorded_on_the_building(self):
		unit = self.house()
		self.own_building(unit.building)
		self.assertEqual(ownership.effective_owner(unit.name), (self.owner.name, self.owner_contact.name))
		self.assertFalse(frappe.db.get_value("Unit", unit.name, "owner_customer"))
		self.assertEqual(sessions.units_of(self.owner.name), [unit.name])
		self.assertIn(self.owner.name, frappe.get_all("Unit Ownership History", filters={"parent": unit.name}, pluck="owner_customer"))
		log = frappe.get_all("Staff Action Log", filters={"reference_doctype": "Building", "reference_name": unit.building}, pluck="action")
		self.assertEqual(log, ["Change of owner"])

	def test_the_building_fills_the_owners_contact_from_the_customer(self):
		doc = frappe.get_doc("Building", self.house().building)
		doc.owner_customer = self.owner.name
		doc.save(ignore_permissions=True)
		self.assertEqual(doc.owner_contact, self.owner_contact.name)

	def test_a_unit_cannot_be_given_an_owner_even_while_the_building_has_none(self):
		unit = self.house()
		for in_import in (False, True):
			frappe.flags.in_import = in_import
			self.addCleanup(frappe.flags.pop, "in_import", None)
			with self.assertRaisesRegex(frappe.ValidationError, "single-unit"):
				self.own_unit(unit)

	def test_it_cannot_be_converted_to_unit_ownership(self):
		unit = self.house()
		self.own_building(unit.building)
		with self.assertRaisesRegex(frappe.ValidationError, "single-unit"):
			ownership.to_units(unit.building, "Sale")

	def test_old_data_is_listed_and_moved_to_the_building(self):
		unit = self.house()
		frappe.db.set_value("Unit", unit.name, {"owner_customer": self.owner.name, "owner_contact": self.owner_contact.name})
		self.assertIn(unit.building, {r["building"] for r in ownership_conflicts.execute()[1]})
		self.assertEqual(ownership.effective_owner(unit.name)[0], self.owner.name)
		with self.assertRaisesRegex(frappe.ValidationError, "Move it to the building"):
			self.own_building(unit.building)
		self.assertEqual(ownership.to_building(unit.building, "Entered before decision 43"), [unit.name])
		self.assertEqual(frappe.db.get_value("Building", unit.building, ["owner_customer", "owner_contact"]), (self.owner.name, self.owner_contact.name))
		self.assertFalse(frappe.db.get_value("Unit", unit.name, "owner_customer"))
		self.assertEqual(ownership.effective_owner(unit.name)[0], self.owner.name)
		self.assertNotIn(unit.building, {r["building"] for r in ownership_conflicts.execute()[1]})


class TestOneOwnerOfEveryFlat(OwnershipBase):
	def test_the_owner_on_every_unit_moves_to_the_building(self):
		building, units = self.flats(3)
		for unit in units[:2]:
			self.own_unit(unit)
		with self.assertRaisesRegex(frappe.ValidationError, "not every unit"):
			ownership.to_building(building, "One owner")
		self.own_unit(units[2])
		self.assertEqual(set(ownership.to_building(building, "One owner")), {u.name for u in units})
		for unit in units:
			self.assertEqual(ownership.effective_owner(unit.name), (self.owner.name, self.owner_contact.name))
			self.assertFalse(frappe.db.get_value("Unit", unit.name, "owner_customer"))

	def test_different_owners_are_not_moved(self):
		building, (mine, theirs) = self.flats(2)
		self.own_unit(mine)
		self.own_unit(theirs, make_customer(f"Other {frappe.generate_hash(length=6)}"), make_contact("Other", unique_phone()))
		with self.assertRaisesRegex(frappe.ValidationError, "different owners"):
			ownership.to_building(building, "One owner")


class TestOccupantServicesOnly(OwnershipBase):
	"""Decision 45: an owner is optional, per unit; nothing looks for a missing one."""

	def block(self, building_type="Flats", n=3):
		building, units = self.flats(n, building_type)
		frappe.db.set_value("Building", building, "occupant_services_only", 1)
		return building, units

	def test_a_new_building_in_the_willcrown_block_is_ticked_unless_unticked(self):
		company = frappe.db.get_value("Block", WILLCROWN_BLOCK, "company")
		if not company:
			company = self.company
			frappe.get_doc({"doctype": "Block", "block_name": WILLCROWN_BLOCK, "company": company}).insert(ignore_permissions=True)

		def made(in_import=False, **values):
			frappe.flags.in_import = in_import
			self.addCleanup(frappe.flags.pop, "in_import", None)
			doc = frappe.get_doc({"doctype": "Building", "building_name": f"Test Building {frappe.generate_hash(length=8)}", "company": company,
				"building_type": "Flats", **values}).insert(ignore_permissions=True)
			return frappe.db.get_value("Building", doc.name, "occupant_services_only")

		for in_import in (False, True):
			self.assertEqual(made(in_import, block=WILLCROWN_BLOCK), 1)
			self.assertEqual(made(in_import, block=WILLCROWN_BLOCK, occupant_services_only=0), 0)
			self.assertEqual(made(in_import), 0)

	def test_every_combination_of_owner_and_occupant_is_valid(self):
		building, (both, tenant_only, owner_only) = self.block()
		add_occupant(frappe.get_doc("Unit", both.name), self.owner_contact, self.owner, role="Primary Resident", is_primary=1)
		self.own_unit(both)
		tenant = self.tenant(tenant_only)
		self.own_unit(owner_only)
		state = {u.name: frappe.db.get_value("Unit", u.name, ["status", "owner_occupied"]) for u in (both, tenant_only, owner_only)}
		self.assertEqual(state, {both.name: ("Occupied", 1), tenant_only.name: ("Occupied", 0), owner_only.name: ("Vacant", 0)})
		self.assertEqual(ownership.effective_owner(tenant_only.name), (None, None))
		self.assertEqual(billing.billed_customer(tenant_only.name, OCCUPANT), tenant.name)
		self.assertEqual(set(sessions.units_of(self.owner.name)), {both.name, owner_only.name})

	def test_the_building_takes_no_owner_and_a_house_may_record_one_on_the_unit(self):
		building, _units = self.block()
		with self.assertRaisesRegex(frappe.ValidationError, "occupant services only"):
			self.own_building(building)
		_house, (unit,) = self.block("Standalone", 1)
		self.own_unit(unit)
		self.assertEqual(ownership.effective_owner(unit.name)[0], self.owner.name)

	def test_it_is_not_listed_as_a_conflict(self):
		building, (unit,) = self.block("Standalone", 1)
		self.own_unit(unit)
		self.assertNotIn(building, {r["building"] for r in ownership_conflicts.execute()[1]})

	def test_no_owner_charge_and_no_clearance_where_none_is_recorded(self):
		_building, (known, unknown) = self.block(n=2)
		self.own_unit(known)
		self.tenant(unknown)
		settings = frappe.get_doc("Estate Settings", self.company)
		for row in settings.default_charges:
			row.billed_party, row.if_unit_vacant = OWNER, "Bill the owner"
		parties = lambda u: {l["billed_party"] for l in monthly.fee_lines(frappe.get_doc("Unit", u.name), settings)}
		self.assertNotIn(OWNER, parties(unknown))
		self.settings(enable_two_step_moveout=1, enable_landlord_portal=1, enable_landlord_clearance=1, lifecycle_change_reason="Test")
		self.assertEqual(moveout.clearance_for(frappe.get_doc("Unit", unknown.name), True)[0], moveout.CLEARED)
		self.assertFalse(moveout.unit_state(unknown.name)["owner"]["expected"])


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
