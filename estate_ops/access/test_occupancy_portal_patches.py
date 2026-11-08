"""Portal access, onboarding roles and the data patches of the occupancy model."""

import frappe

from estate_ops.access.test_occupancy_model import OccupancyBase
from estate_ops.portal import onboarding
from estate_ops.portal.context import get_portal_customer
from estate_ops.portal.website_users import sync_verified_occupants


class TestPortalIsPrimaryResidentOnly(OccupancyBase):
	def _login_user_for(self, contact):
		email = self._user("Customer", user_type="Website User")
		frappe.db.set_value("Contact", {"user": email}, "user", None)  # User.insert made its own Contact; ours is the resident
		frappe.db.set_value("Contact", contact.name, "user", email)
		return email

	def test_primary_resident_reaches_the_portal_members_do_not(self):
		rita_user = self._login_user_for(self.rita)
		ada_user = self._login_user_for(self.ada)
		sam_user = self._login_user_for(self.sam)

		frappe.set_user(rita_user)
		self.assertEqual(get_portal_customer(), (self.rita.name, self.customer.name))
		for member_user in (ada_user, sam_user):
			frappe.set_user(member_user)
			with self.assertRaises(frappe.PermissionError) as ctx:
				get_portal_customer()
			self.assertIn("Portal access is available to the primary resident and the deputy only", str(ctx.exception))

	def test_only_the_primary_resident_gets_a_website_user_on_verification(self):
		unit = frappe.get_doc("Unit", self.unit.name)
		for row in unit.occupants:
			row.whatsapp_verified = 1
		sync_verified_occupants(unit)
		self.assertTrue(frappe.db.get_value("Contact", self.rita.name, "user"))
		self.assertFalse(frappe.db.get_value("Contact", self.ada.name, "user"))
		self.assertFalse(frappe.db.get_value("Contact", self.sam.name, "user"))


class TestOnboardingRoles(OccupancyBase):
	def test_household_needs_a_primary_resident_and_shares_their_customer(self):
		with self.assertRaises(frappe.ValidationError):
			onboarding.onboard_resident(self.other_unit.name, "Hh", "Member", unique(), "Household")
		out = onboarding.onboard_resident(self.unit.name, "New", "Member", unique(), "Household")
		self.assertEqual(out["customer"], self.customer.name)

	def test_one_primary_resident_per_unit(self):
		with self.assertRaises(frappe.ValidationError):
			onboarding.onboard_resident(self.unit.name, "Second", "Primary", unique(), "Primary Resident")
		out = onboarding.onboard_resident(self.other_unit.name, "First", "Primary", unique(), "Primary Resident")
		unit = frappe.get_doc("Unit", self.other_unit.name)
		self.assertEqual((unit.status, unit.occupant), ("Occupied", out["customer"]))

	def test_owner_and_tenant_are_not_roles_any_more(self):
		for role in ("Owner", "Tenant"):
			with self.assertRaises(frappe.ValidationError):
				onboarding.onboard_resident(self.other_unit.name, "X", "Y", unique(), role)


def unique():
	from estate_ops.utils.estate_test_fixtures import unique_phone

	return unique_phone()


class TestDataPatches(OccupancyBase):
	def test_old_owner_and_tenant_rows_are_migrated(self):
		from estate_ops.patches import migrate_occupant_roles

		unit = frappe.get_doc("Unit", self.other_unit.name)
		for i, (role, primary) in enumerate((("Owner", 1), ("Tenant", 0), ("Owner", 0), ("Staff", 0))):
			frappe.db.sql(
				"""insert into `tabUnit Occupant` (name, parent, parenttype, parentfield, idx, contact, customer, role, is_primary, creation, modified, owner, modified_by, docstatus)
				values (%s, %s, 'Unit', 'occupants', %s, %s, %s, %s, %s, now(), now(), 'Administrator', 'Administrator', 0)""",
				(f"legacy{i}{frappe.generate_hash(length=6)}", unit.name, i + 1, self.ada.name, self.customer.name, role, primary),
			)
		migrate_occupant_roles.execute()
		rows = frappe.db.sql("select role, is_primary from `tabUnit Occupant` where parent = %s order by idx", unit.name)
		self.assertEqual(rows, (("Primary Resident", 1), ("Household", 0), ("Household", 0), ("Staff", 0)))

	def test_test_unit_is_migrated_to_an_owner_occupier(self):
		from estate_ops.patches import occupancy_model_data

		if not frappe.db.exists("Unit", "TEST-01"):
			self.skipTest("no TEST-01 on this site")
		occupancy_model_data.execute()
		unit = frappe.get_doc("Unit", "TEST-01")
		primary = next(r for r in unit.occupants if r.is_primary)
		self.assertEqual(primary.role, "Primary Resident")
		self.assertEqual(frappe.db.get_value("Building", unit.building, "owner_contact"), primary.contact)
		self.assertEqual(unit.owner_occupied, 1)
		two = [r for r in unit.occupants if r.role == "Household"]
		self.assertTrue(all(not r.is_primary for r in two))
