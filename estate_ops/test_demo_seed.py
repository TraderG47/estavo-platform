"""Phase 7: demo data only on staging sites, made-up people who are never messaged."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops import demo_seed
from estate_ops.utils.estate_test_fixtures import make_company

COMPANY = "Demo Seed Test Estate"


class TestDemoSeed(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		make_company(COMPANY)
		self.addCleanup(frappe.db.rollback)

	def conf(self, **values):
		p = patch.dict(frappe.local.conf, values)
		p.start()
		self.addCleanup(p.stop)

	def test_refused_on_a_customer_site(self):
		self.conf(estavo_staging=0)
		with self.assertRaises(frappe.PermissionError):
			demo_seed.seed(COMPANY, bill=False)
		self.assertFalse(demo_seed.seeded(COMPANY))

	def test_an_estate_gets_buildings_units_and_fictional_residents_once(self):
		self.conf(estavo_staging=1, estavo_tenant_type="estate")
		result = demo_seed.seed(COMPANY, bill=False)
		self.assertEqual(result["units"], 20)
		self.assertEqual(frappe.db.count("Unit", {"company": COMPANY}), 20)
		self.assertEqual(demo_seed.seed(COMPANY, bill=False), {"seeded": False, "reason": "already seeded"})
		self.assertEqual(frappe.db.count("Unit", {"company": COMPANY}), 20)
		units = frappe.get_all("Unit", filters={"company": COMPANY}, pluck="name")
		rows = frappe.get_all("Unit Occupant", filters={"parent": ["in", units]}, fields=["contact", "whatsapp_verified"])
		self.assertEqual(len(rows), 20)
		self.assertFalse(any(r.whatsapp_verified for r in rows))
		from estate_ops.whatsapp import optin

		for contact in {r.contact for r in rows}:
			self.assertFalse(frappe.get_all("Contact Phone", filters={"parent": contact}))
			emails = frappe.get_all("Contact Email", filters={"parent": contact}, pluck="email_id")
			self.assertTrue(emails and all(e.endswith("@" + demo_seed.DOMAIN) for e in emails))
			self.assertFalse(optin.is_opted_in(contact))

	def test_a_rental_tenant_gets_a_landlord_and_tenants(self):
		self.conf(estavo_staging=1, estavo_tenant_type="rental")
		self.assertEqual(demo_seed.seed(COMPANY, bill=False)["units"], 12)
		owners = set(frappe.get_all("Unit", filters={"company": COMPANY, "unit_type": "Flat"}, pluck="owner_customer"))
		self.assertEqual(len(owners), 1)  # one landlord for the block


class TestServiceRecords(IntegrationTestCase):
	"""One record of each service doctype, so forms can be opened. Nothing is sent."""

	def setUp(self):
		frappe.set_user("Administrator")
		make_company("Demo Service Records Estate")
		self.addCleanup(frappe.db.rollback)
		p = patch.dict(frappe.local.conf, {"estavo_staging": 1, "estavo_tenant_type": "estate"})
		p.start()
		self.addCleanup(p.stop)

	def test_every_listed_record_is_made_once_and_none_is_skipped(self):
		company = "Demo Service Records Estate"
		demo_seed.seed(company, bill=False)
		again = demo_seed.seed_service_records(company)
		self.assertEqual(again["skipped"], [])
		self.assertEqual(again["created"], [], "seed() already made them: a second call must make nothing")
		for doctype in ("Gate", "Access Code", "Infraction", "Levy Run", "Access Hold", "Move Out Request", "Estate Notice"):
			self.assertTrue(frappe.db.count(doctype, {"company": company}) if doctype != "Gate" else frappe.db.exists("Gate", "Demo Main Gate"), doctype)
		codes = frappe.get_all("Access Code", filters={"company": company}, fields=["name", "uses_count"])
		self.assertEqual(len(codes), 2)
		self.assertEqual(len(frappe.get_all("Access Code Use", filters={"parent": ["in", [c.name for c in codes]]})), 1)
		self.assertEqual(frappe.db.get_value("Estate Notice", {"company": company}, "status"), "Draft")

	def test_it_is_refused_off_staging(self):
		with patch.dict(frappe.local.conf, {"estavo_staging": 0}), self.assertRaises(frappe.PermissionError):
			demo_seed.seed_service_records("Demo Service Records Estate")
