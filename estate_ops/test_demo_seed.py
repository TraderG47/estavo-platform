"""Phase 7: demo data only on staging sites, made-up people who are never messaged."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, today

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


class TestPageLinks(IntegrationTestCase):
	"""The guest links ops/clickthrough.sh opens after each deploy: each must render through Frappe's own page renderer, so a 500 on a public page fails here first."""

	def setUp(self):
		frappe.set_user("Administrator")
		make_company(COMPANY)
		frappe.db.set_single_value("Global Defaults", "default_company", COMPANY)
		self.addCleanup(frappe.db.rollback)
		p = patch.dict(frappe.local.conf, {"estavo_staging": 1, "estavo_tenant_type": "estate"})
		p.start()
		self.addCleanup(p.stop)
		p = patch("frappe.db.commit")
		p.start()
		self.addCleanup(p.stop)
		demo_seed.seed(COMPANY, bill=False)

	def render(self, path):
		from werkzeug.test import EnvironBuilder
		from werkzeug.wrappers import Request

		from frappe.website.serve import get_response

		frappe.set_user("Guest")
		frappe.local.request = Request(EnvironBuilder(path=path).get_environ())
		frappe.local.form_dict = frappe._dict()
		frappe.local.response = frappe._dict()
		response = get_response(path)
		return response.status_code, response.get_data(as_text=True).lower()

	def test_refused_on_a_customer_site(self):
		with patch.dict(frappe.local.conf, {"estavo_staging": 0}):
			with self.assertRaises(frappe.PermissionError):
				demo_seed.page_links(seed=1)

	def test_the_three_links_are_made_and_each_renders_for_a_guest(self):
		result = demo_seed.page_links(seed=1)
		self.assertEqual(result["missing"], [])
		self.assertEqual(sorted(result["links"]), ["exit certificate link", "notice link", "pay link", "quit notice link", "renewal offer link", "rent registration link", "rent review link"])
		for label, marker in (("pay link", "this link works for payments until"), ("notice link", "demo published announcement"), ("rent registration link", "send me a code"), ("rent review link", "view my notice"), ("renewal offer link", "view my notice"), ("quit notice link", "view my notice"), ("exit certificate link", "this certificate is genuine")):
			status, body = self.render(result["links"][label])
			self.assertEqual(status, 200, label)
			self.assertIn(marker, body, label)
			self.assertNotIn("traceback", body, label)
			if label == "quit notice link":
				self.assertNotIn("i have received this notice", body)
			if label == "renewal offer link":
				self.assertNotIn("i accept", body)
				self.assertNotIn("120,000", body)
			if label == "rent review link":
				self.assertNotIn("i accept the new rent", body)  # a bare visit shows no figures and takes no answer
				self.assertNotIn("110,000", body)

	def test_the_notice_link_works_again_after_the_demo_notice_left_the_board(self):
		first = demo_seed.page_links(seed=1)
		notice = frappe.db.get_value("Estate Notice", {"subject": "Demo published announcement"})
		frappe.db.set_value("Estate Notice", notice, {"visible_until": add_days(today(), -5), "archived_on": today()})
		self.assertIn("expired", self.render(first["links"]["notice link"])[1])  # it really is a dead link now
		again = demo_seed.page_links(seed=1)
		self.assertIn("demo published announcement", self.render(again["links"]["notice link"])[1])

	def test_a_second_run_reuses_the_records_and_gives_a_fresh_registration_link(self):
		first = demo_seed.page_links(seed=1)
		second = demo_seed.page_links(seed=1)
		self.assertEqual(frappe.db.count("Renter Application", {"invitee_name": "Demo renter (check)"}), 1)
		self.assertEqual(frappe.db.count("Estate Notice", {"subject": "Demo published announcement"}), 1)
		self.assertNotEqual(first["links"]["rent registration link"], second["links"]["rent registration link"])

	def test_without_seed_nothing_is_made_and_the_gaps_are_named(self):
		result = demo_seed.page_links(seed=0)
		self.assertIn("notice link", " ".join(result["missing"]))
		self.assertFalse(frappe.db.exists("Estate Notice", {"subject": "Demo published announcement"}))
