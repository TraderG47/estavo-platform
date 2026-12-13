"""Naming of new Buildings and Units (decided 5 Dec 2026)."""

import frappe
from frappe.tests import IntegrationTestCase


class TestNaming(IntegrationTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def building(self, name, is_new=True):
		doc = frappe.get_doc({"doctype": "Building", "building_name": name})
		if is_new:
			doc.set("__islocal", 1)
		return doc

	def unit(self, building, name):
		doc = frappe.get_doc({"doctype": "Unit", "building": building, "unit_name": name})
		doc.set("__islocal", 1)
		return doc

	def test_building_names(self):
		for good in ("KBH5c", "KBH17", "KBH24b", "KBH9-11", "WCB3", "Any Other Name"):
			self.building(good).validate_naming()
		for bad in ("KBH05", "WCB03", "KBH 5", "WCB3a"):
			self.assertRaises(frappe.ValidationError, self.building(bad).validate_naming)

	def test_unit_names(self):
		for building, name in (("KBH5c", "KBH5c"), ("KBH17", "KBH17-UNT-2"), ("KBH9-11", "KBH9-11-UNT-A2"), ("WCB3", "WCB3-FLAT-4"), ("Other", "Flat 04")):
			self.unit(building, name).validate_naming()
		for building, name in (("KBH17", "KBH17-UNT-02"), ("WCB3", "WCB3-FLAT-04"), ("WCB3", "FLAT-4"), ("KBH17", "KBH17UNT")):
			self.assertRaises(frappe.ValidationError, self.unit(building, name).validate_naming)
