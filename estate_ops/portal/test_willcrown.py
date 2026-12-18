"""Willcrown register loader (addendum §10.2), the "no Flat 13" rule, the Willcrown address and waive stamping."""

import secrets
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops.utils import willcrown
from estate_ops.utils.address import WILLCROWN_BLOCK, unit_address
from estate_ops.utils.estate_test_fixtures import make_company, make_unit
from estate_ops.utils.role_users import as_user, make_user

COMPANY = "Willcrown Loader Test Co"
EXPECTED = {"WCB1": 16, "WCB2": 16, "WCB3": 16, "WCB4": 20, "WCB5": 16, "WCB6": 20}


class TestWillcrown(IntegrationTestCase):
	def setUp(self):
		commit = patch.object(frappe.db, "commit")
		commit.start()
		self.addCleanup(commit.stop)
		make_company(COMPANY)
		if not frappe.db.exists("Block", WILLCROWN_BLOCK):
			frappe.get_doc({"doctype": "Block", "block_name": WILLCROWN_BLOCK, "company": COMPANY, "requires_landlord_clearance": 0}).insert(ignore_permissions=True)
		for fee in (willcrown.CHARGE, *willcrown.WAIVED):
			if not frappe.db.exists("Item", fee):
				frappe.get_doc({"doctype": "Item", "item_code": fee, "item_group": "All Item Groups", "stock_uom": "Nos", "is_stock_item": 0}).insert(ignore_permissions=True)
		frappe.set_user("Administrator")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_the_plan_is_104_flats_without_a_flat_13(self):
		self.assertEqual({code: len(willcrown.flat_numbers(last)) for code, _, last in willcrown.BLOCKS}, EXPECTED)
		self.assertEqual(sum(EXPECTED.values()), 104)
		for _, _, last in willcrown.BLOCKS:
			self.assertNotIn(13, willcrown.flat_numbers(last))

	def test_a_dry_run_changes_nothing(self):
		before = frappe.db.count("Unit")
		counts = willcrown.load(dry_run=1)
		self.assertEqual(counts["total"], 104)
		self.assertEqual(frappe.db.count("Unit"), before)

	def test_load_creates_every_flat_once_and_a_second_load_changes_nothing(self):
		counts = willcrown.load(dry_run=0)
		self.assertEqual(counts["total"], 104)
		for code, flats in EXPECTED.items():
			self.assertEqual(counts[code]["created"] + counts[code]["existing"], flats)
			self.assertEqual(frappe.db.count("Unit", {"building": code}), flats)
		self.assertFalse(frappe.db.exists("Unit", "WCB1-FLAT-13"))
		self.assertTrue(frappe.db.exists("Unit", "WCB4-FLAT-21"))
		again = willcrown.load(dry_run=0)
		self.assertTrue(all(again[code]["created"] == 0 for code in EXPECTED))
		self.assertEqual(frappe.db.count("Unit", {"building": ["like", "WCB%"]}), 104)

	def test_a_new_flat_is_vacant_with_only_the_willcrown_charge(self):
		willcrown.load(dry_run=0)
		unit = frappe.get_doc("Unit", "WCB2-FLAT-14")
		self.assertEqual((unit.status, unit.unit_label, unit.unit_type, unit.owner_customer), ("Vacant", "Flat 14", "Flat", None))
		rows = {r.fee: r for r in unit.charge_settings}
		self.assertEqual(rows[willcrown.CHARGE].amount_override, 400)
		for fee in willcrown.WAIVED:
			self.assertTrue(rows[fee].waive and rows[fee].active and not rows[fee].amount_override)
		self.assertTrue(all(r.set_by and r.set_on for r in unit.charge_settings))

	def test_an_existing_building_and_unit_are_left_alone(self):
		willcrown.load(dry_run=0)
		frappe.db.set_value("Unit", "WCB5-FLAT-3", "unit_label", "Flat Three")
		frappe.db.set_value("Building", "WCB5", "display_name", "Lemon (renamed)")
		willcrown.load(dry_run=0)
		self.assertEqual(frappe.db.get_value("Unit", "WCB5-FLAT-3", "unit_label"), "Flat Three")
		self.assertEqual(frappe.db.get_value("Building", "WCB5", "display_name"), "Lemon (renamed)")

	def test_only_a_system_manager_can_load(self):
		with as_user(make_user("Estate Administrator")), self.assertRaises(frappe.PermissionError):
			willcrown.load(dry_run=1)

	def test_flat_13_is_refused_in_willcrown_only(self):
		willcrown.load(dry_run=0)
		for label, name in (("Flat 13", "WCB1-FLAT-99"), (" flat  13 ", "WCB1-FLAT-98"), ("Flat 7", "WCB1-FLAT-13")):
			with self.assertRaises(frappe.ValidationError):
				frappe.get_doc({"doctype": "Unit", "unit_name": name, "unit_label": label, "company": COMPANY, "building": "WCB1", "unit_type": "Flat"}).insert()
		other = make_unit(COMPANY, unit_type="Flat", building_type="Flats", unit_label="Flat 13")  # outside Willcrown it is allowed
		self.assertEqual(other.unit_label, "Flat 13")

	def test_the_willcrown_address(self):
		willcrown.load(dry_run=0)
		self.assertEqual(unit_address("WCB1-FLAT-4"), "Willcrown Tangerine (Block 1), Flat 4")
		self.assertEqual(unit_address("WCB6-FLAT-21"), "Willcrown Orange (Block 6), Flat 21")
		frappe.db.set_value("Building", "WCB2", "display_name", None)
		self.assertEqual(unit_address("WCB2-FLAT-1"), "Willcrown (Block 2), Flat 1")
		unit = make_unit(COMPANY, unit_type="Flat", building_type="Flats", unit_label="Flat 2")
		self.assertNotIn("Willcrown", unit_address(unit.name))

	def test_changing_a_waiver_is_stamped(self):
		willcrown.load(dry_run=0)
		unit = frappe.get_doc("Unit", "WCB1-FLAT-1")
		row = next(r for r in unit.charge_settings if r.fee == "LAWMA Fee")
		row.set_by, row.set_on = None, None
		row.waive = 0
		row.amount_override = 50
		unit.save()
		unit.reload()
		row = next(r for r in unit.charge_settings if r.fee == "LAWMA Fee")
		self.assertEqual(row.set_by, frappe.session.user)
		unit_row = next(r for r in unit.charge_settings if r.fee == "Monthly estate dues")
		unit_row.set_by = None
		unit_row.waive = 0
		unit.save()
		unit.reload()
		self.assertTrue(next(r for r in unit.charge_settings if r.fee == "Monthly estate dues").set_by)
