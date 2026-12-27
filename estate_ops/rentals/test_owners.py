"""Rent module R1a: building owners as dated rows (shares add to 100% on every date, one primary, history kept), the unit's letting fields and derived
occupancy, and the `rentals` switch."""
import datetime as dt
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops import feature_list, services
from estate_ops.rentals import occupancy, owners
from estate_ops.utils.estate_test_fixtures import make_company


def row(owner, share, role="co-owner", start="2027-01-01", end=None, idx=1, name=None):
	return frappe._dict(owner_party=owner, share_percent=share, role=role, start_date=start, end_date=end, idx=idx, name=name)


class TestTheRules(IntegrationTestCase):
	"""check_rows is pure: no database, no company."""

	def problems(self, *rows):
		return owners.check_rows(list(rows))

	def test_one_owner_at_100_percent_is_fine(self):
		self.assertEqual(self.problems(row("A", 100, "primary")), [])

	def test_a_building_needs_an_owner(self):
		self.assertTrue(self.problems())

	def test_shares_must_add_up_to_100_on_every_date(self):
		self.assertEqual(self.problems(row("A", 60, "primary"), row("B", 40, idx=2)), [])
		bad = self.problems(row("A", 60, "primary"), row("B", 30, idx=2))
		self.assertTrue(any("90" in p for p in bad), bad)

	def test_exactly_one_primary_on_any_date(self):
		self.assertTrue(any("primary" in p for p in self.problems(row("A", 50), row("B", 50, idx=2))))
		self.assertTrue(any("primary" in p for p in self.problems(row("A", 50, "primary"), row("B", 50, "primary", idx=2))))

	def test_a_change_of_owner_is_a_new_row_and_the_shares_hold_on_the_day_it_starts(self):
		ok = self.problems(row("A", 100, "primary", end="2027-06-30"), row("B", 100, "primary", start="2027-07-01", idx=2))
		self.assertEqual(ok, [])
		gap = self.problems(row("A", 100, "primary", end="2027-06-30"), row("B", 100, "primary", start="2027-08-01", idx=2))
		self.assertTrue(any("no owner" in p for p in gap), gap)
		overlap = self.problems(row("A", 100, "primary", end="2027-07-15"), row("B", 100, "primary", start="2027-07-01", idx=2))
		self.assertTrue(overlap)

	def test_an_end_before_a_start_and_a_share_outside_0_to_100_are_refused(self):
		self.assertTrue(any("end date" in p for p in self.problems(row("A", 100, "primary", start="2027-05-01", end="2027-04-01"))))
		self.assertTrue(any("share" in p for p in self.problems(row("A", 0, "primary"))))
		self.assertTrue(any("share" in p for p in self.problems(row("A", 101, "primary"))))

	def test_one_owner_cannot_appear_twice_for_the_same_dates(self):
		self.assertTrue(any("twice" in p for p in self.problems(row("A", 50, "primary"), row("A", 50, idx=2))))

	def test_primary_owner_on_a_date(self):
		rows = [row("A", 100, "primary", end="2027-06-30"), row("B", 100, "primary", start="2027-07-01", idx=2)]
		self.assertEqual((owners.primary_owner_on(rows, dt.date(2027, 3, 1)), owners.primary_owner_on(rows, dt.date(2027, 9, 1))), ("A", "B"))


class TestTheBuilding(IntegrationTestCase):
	def setUp(self):
		self.company = make_company("Rent R1 Estate")
		self.addCleanup(frappe.db.rollback)
		self.customers = []
		for n in ("Owner One", "Owner Two"):
			name = f"{n} {frappe.generate_hash(length=5)}"
			frappe.get_doc({"doctype": "Customer", "customer_name": name, "customer_type": "Individual"}).insert(ignore_permissions=True)
			self.customers.append(name)

	def building(self, owner_rows, enabled=True, name=None):
		doc = frappe.get_doc({"doctype": "Building", "building_name": name or f"RB{frappe.generate_hash(length=5)}", "company": self.company, "building_type": "Flats",
		                      "owners": owner_rows})
		with patch.object(owners, "enabled", return_value=enabled):
			doc.insert(ignore_permissions=True)
		return doc

	def rows(self, *specs):
		return [{"owner_party": o, "share_percent": s, "role": r, "start_date": "2020-01-01", **({"end_date": e} if e else {})} for o, s, r, e in specs]

	def test_shares_that_do_not_add_up_are_refused_when_the_module_is_on(self):
		with self.assertRaises(frappe.ValidationError):
			self.building(self.rows((self.customers[0], 60, "primary", None), (self.customers[1], 30, "co-owner", None)))

	def test_the_same_rows_are_not_checked_where_the_module_is_off(self):
		self.building(self.rows((self.customers[0], 60, "primary", None), (self.customers[1], 30, "co-owner", None)), enabled=False)

	def test_the_buildings_owner_follows_the_primary_owner_today(self):
		doc = self.building(self.rows((self.customers[0], 70, "co-owner", None), (self.customers[1], 30, "primary", None)))
		self.assertEqual(doc.owner_customer, self.customers[1])

	def test_a_saved_row_cannot_be_edited_or_deleted_only_ended(self):
		doc = self.building(self.rows((self.customers[0], 100, "primary", None)))
		with patch.object(owners, "enabled", return_value=True):
			doc.reload()
			doc.owners[0].share_percent = 90
			with self.assertRaises(frappe.ValidationError):
				doc.save(ignore_permissions=True)
			doc.reload()
			doc.owners = []
			with self.assertRaises(frappe.ValidationError):
				doc.save(ignore_permissions=True)
			doc.reload()
			doc.owners[0].end_date = "2027-06-30"
			doc.append("owners", {"owner_party": self.customers[1], "share_percent": 100, "role": "primary", "start_date": "2027-07-01"})
			doc.save(ignore_permissions=True)  # ending a row and adding the new owner is the way
		self.assertEqual(len(frappe.get_doc("Building", doc.name).owners), 2)

	def test_owners_of_a_building_on_a_date(self):
		doc = self.building(self.rows((self.customers[0], 60, "primary", None), (self.customers[1], 40, "co-owner", None)))
		got = owners.owners_of(doc.name, "2021-03-01")
		self.assertEqual(sorted((o["owner"], o["share"], o["role"]) for o in got), sorted([(self.customers[0], 60.0, "primary"), (self.customers[1], 40.0, "co-owner")]))


class TestTheUnit(IntegrationTestCase):
	def unit(self, **kw):
		base = dict(unavailable=0, unavailable_reason="", unavailable_from=None, unavailable_to=None, asking_rent=0, asking_frequency="", vacant_since=None)
		return frappe._dict({**base, **kw})

	def test_a_unit_is_vacant_unless_it_is_unavailable_today(self):
		self.assertEqual(occupancy.status_of(self.unit()), occupancy.VACANT)
		u = self.unit(unavailable=1, unavailable_reason="repairs", unavailable_from="2000-01-01")
		self.assertEqual(occupancy.status_of(u), occupancy.UNAVAILABLE)
		past = self.unit(unavailable=1, unavailable_reason="repairs", unavailable_from="2000-01-01", unavailable_to="2000-02-01")
		self.assertEqual(occupancy.status_of(past), occupancy.VACANT)

	def test_unavailable_needs_a_reason_and_a_start_date_and_sane_dates(self):
		with self.assertRaises(frappe.ValidationError):
			occupancy.validate(self.unit(unavailable=1))
		with self.assertRaises(frappe.ValidationError):
			occupancy.validate(self.unit(unavailable=1, unavailable_reason="x", unavailable_from="2027-05-01", unavailable_to="2027-04-01"))

	def test_an_asking_rent_needs_its_frequency_and_vacant_since_is_kept_by_the_system(self):
		with self.assertRaises(frappe.ValidationError):
			occupancy.validate(self.unit(asking_rent=500000))
		u = self.unit(asking_rent=500000, asking_frequency="yearly")
		occupancy.validate(u)
		self.assertEqual(str(u.vacant_since), frappe.utils.today())
		gone = self.unit(unavailable=1, unavailable_reason="owner use", unavailable_from="2000-01-01", vacant_since="2027-01-01")
		occupancy.validate(gone)
		self.assertIsNone(gone.vacant_since)


class TestTheSwitch(IntegrationTestCase):
	def test_the_rentals_feature_is_declared_and_a_rental_business_has_it_in_its_base_set(self):
		self.assertIn("rentals", feature_list.FEATURES)
		self.assertIn("rentals", feature_list.BASE["rental"])
		self.assertNotIn("rentals", feature_list.BASE["estate"])

	def test_the_service_is_on_by_default_for_a_rental_business_and_off_for_an_estate(self):
		self.assertEqual(services.SERVICES["rentals"].default, {"estate": 0, "rental": 1})
		self.assertEqual(services.SERVICES["rentals"].field, "service_rentals")
		self.assertTrue(frappe.get_meta("Estate Settings").get_field("service_rentals"))
