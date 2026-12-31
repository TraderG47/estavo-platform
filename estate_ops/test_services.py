"""Phase 5r (spec 8.1): Services & modules switches, with the rental defaults."""

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops import services
from estate_ops.billing.setup import setup_billing
from estate_ops.utils.estate_test_fixtures import make_company, make_unit

COMPANY = "Services Test Estate"


class ServicesBase(IntegrationTestCase):
	kind = "estate"

	def setUp(self):
		frappe.set_user("Administrator")
		make_company(COMPANY)
		setup_billing(COMPANY)
		conf = patch.dict(frappe.local.conf, {"estavo_tenant_type": self.kind})
		conf.start()
		self.addCleanup(conf.stop)
		self.addCleanup(frappe.db.rollback)
		# only this estate on the site, for the site-wide checks
		only = patch.object(services, "any_enabled", side_effect=lambda code: services.service_enabled(COMPANY, code))
		only.start()
		self.addCleanup(only.stop)
		# ... and it is the site's default estate: without this the answer depended on which other Estate Settings the test database held
		from estate_ops import branding

		default = patch.object(branding, "estate_company", side_effect=lambda company=None: company or COMPANY)
		default.start()
		self.addCleanup(default.stop)

	def switch(self, code, on):
		frappe.db.set_value("Estate Settings", COMPANY, services.SERVICES[code].field, int(on))


class TestEstateDefaults(ServicesBase):
	def test_an_estate_is_entitled_to_every_service_and_all_but_two_are_on(self):
		"""Gabriel, 19 Dec: short-let and change of ownership are entitled but off by default on a new estate. The Rent module is not part of an estate's base set."""
		services.apply_defaults(COMPANY, "estate")
		off = {"short_let", "ownership_change", "rentals", "isp_netavo"}  # the Rent module (R1, 27 Dec): an estate that lets units is entitled to it first, then turns it on
		for code in services.SERVICES:
			if code in ("rentals", "isp_netavo"):  # neither is in an estate's base set: the Master grants them first (NETAVO is assigned by the Master, spec 1)
				self.assertFalse(services.entitled(code), code)
				self.assertFalse(services.service_enabled(COMPANY, code), code)
				continue
			self.assertTrue(services.entitled(code), code)
			self.assertEqual(services.service_enabled(COMPANY, code), code not in off, code)
		self.switch("short_let", 1)  # the estate may turn them on: entitled, so the switch takes effect
		self.assertTrue(services.service_enabled(COMPANY, "short_let"))

	def test_a_switch_that_is_off_is_off(self):
		self.switch("fines", 0)
		self.assertFalse(services.service_enabled(COMPANY, "fines"))
		self.assertTrue(services.service_enabled(COMPANY, "access_codes"))

	def test_its_records_are_refused_and_not_listed(self):
		self.switch("access_codes", 0)
		self.assertIs(services.has_permission(frappe._dict(doctype="Access Code", company=COMPANY)), False)
		self.assertEqual(services.query_access_codes(), "1=0")
		self.switch("access_codes", 1)
		self.assertIs(services.has_permission(frappe._dict(doctype="Access Code", company=COMPANY)), True)
		self.assertIsNone(services.query_access_codes())

	def test_a_document_of_an_enabled_service_is_not_refused_by_frappe_and_one_of_a_disabled_service_is(self):
		"""Frappe's document-level check treats a controller answer of None as a refusal: the hook must say True when it has no objection."""
		from estate_ops.utils.role_users import make_user

		user = make_user("Estate Administrator")
		doc = frappe.get_doc({"doctype": "Gate", "gate_name": "G", "company": COMPANY})
		with patch.object(services, "service_enabled", return_value=True), patch.object(services, "any_enabled", return_value=True):
			self.assertTrue(frappe.has_permission("Gate", "read", doc, user=user))
		with patch.object(services, "service_enabled", return_value=False), patch.object(services, "any_enabled", return_value=False):
			self.assertFalse(frappe.has_permission("Gate", "read", doc, user=user))

	def test_its_whatsapp_commands_answer_as_unknown_and_leave_help(self):
		self.switch("access_codes", 0)
		for command in ("CODE", "SPECIAL", "CODES", "CODES_REPORT"):
			self.assertFalse(services.command_enabled(command), command)
		self.assertTrue(services.command_enabled("BALANCE"))
		from estate_ops.whatsapp import commands

		with patch.object(commands.aud, "audience_for", return_value=commands.aud.PRIMARY):
			label, reply = commands.dispatch("CONTACT", "CUSTOMER", "CODE Ada")
		self.assertIsNone(label)
		self.assertEqual(reply, ["Unknown command. Reply HELP to see what I can do."])

	def test_its_charge_is_never_raised(self):
		item = frappe.get_all("Item", filters={"estate_access_code_charge": 1}, pluck="name")
		if not item:
			self.skipTest("no access-code charge Item")
		self.switch("access_codes", 0)
		self.assertIn(item[0], services.off_items(COMPANY))
		from estate_ops.billing import monthly

		unit = make_unit(COMPANY, unit_type="Standalone", building_type="Standalone")
		settings = frappe.get_doc("Estate Settings", COMPANY)
		lines = monthly.fee_lines(frappe._dict(frappe.get_doc("Unit", unit.name).as_dict(), occupant="X"), settings)
		self.assertNotIn(item[0], [line["item"] for line in lines])
		self.switch("access_codes", 1)
		lines = monthly.fee_lines(frappe._dict(frappe.get_doc("Unit", unit.name).as_dict(), occupant="X"), settings)
		amount = next((r.amount for r in settings.default_charges if r.item == item[0] and r.unit_type == "Standalone"), 0)
		self.assertEqual(item[0] in [line["item"] for line in lines], bool(amount))

	def test_its_jobs_return_at_once(self):
		ran = []

		@services.job("move_out")
		def nightly():
			ran.append(1)
			return "ran"

		self.switch("move_out", 0)
		self.assertIsNone(nightly())
		self.switch("move_out", 1)
		self.assertEqual(nightly(), "ran")
		from estate_ops.portal import moveout

		self.assertEqual(moveout.apply_due.estavo_service, "move_out")

	def test_its_endpoints_and_pages_refuse(self):
		self.switch("access_codes", 0)

		def request(path, form=None):
			frappe.local.request = frappe._dict(path=path)
			frappe.local.form_dict = frappe._dict(form or {})
			try:
				services.before_request()
			finally:
				frappe.local.request = None

		with self.assertRaises(services.ServiceOff):
			request("/api/method/estate_ops.gate.redeem_key")  # the guest gate key endpoint
		with self.assertRaises(services.ServiceOff):
			request("/api/resource/Access Code")
		with self.assertRaises(services.ServiceOff):
			request("/api/method/frappe.desk.query_report.run", {"report_name": "Access Code History"})
		with self.assertRaises(frappe.PageDoesNotExistError):
			request("/gate")
		request("/api/method/estate_ops.portal.issuelink.submit")  # other services are untouched
		self.switch("access_codes", 1)
		request("/gate")

	def test_the_portal_menu_leaves_it_out(self):
		self.switch("access_codes", 0)
		self.assertFalse(services.page_enabled("/my-estate/access-codes"))
		self.assertTrue(services.page_enabled("/my-estate/invoices"))

	def test_the_workspace_drops_it_and_gets_it_back(self):
		if not frappe.db.exists("Workspace", "Estate"):
			self.skipTest("no Estate workspace")
		self.switch("access_codes", 0)
		services.apply_visibility()
		content = json.loads(frappe.db.get_value("Workspace", "Estate", "content"))
		self.assertNotIn("Active codes today", [b["data"].get("number_card_name") for b in content if b["type"] == "number_card"])
		hidden = frappe.get_all("Workspace Link", filters={"parent": "Estate", "link_to": "Access Code"}, pluck="hidden")
		self.assertTrue(all(hidden))
		self.switch("access_codes", 1)
		services.apply_visibility()
		hidden = frappe.get_all("Workspace Link", filters={"parent": "Estate", "link_to": "Access Code"}, pluck="hidden")
		self.assertFalse(any(hidden))


class TestAccessCodesSwitchOff(ServicesBase):
	def code(self, unit):
		return frappe.get_doc({"doctype": "Access Code", "code_type": "Standard", "unit": unit, "visitor": "Ada"}).insert(ignore_permissions=True)

	def test_switching_off_with_active_codes_needs_the_count_then_expires_and_keeps_them(self):
		self.switch("access_codes", 1)
		unit = make_unit(COMPANY, unit_type="Standalone", building_type="Standalone")
		codes = [self.code(unit.name), self.code(unit.name)]
		active = services.active_codes(COMPANY)
		self.assertGreaterEqual(active, 2)
		settings = frappe.get_doc("Estate Settings", COMPANY)
		settings.service_access_codes = 0
		with self.assertRaises(frappe.ValidationError):
			settings.save()  # a plain save is refused while codes are active
		with self.assertRaises(frappe.ValidationError):
			services.switch_off_access_codes(COMPANY, active + 1)  # not the number shown
		self.assertEqual(services.switch_off_access_codes(COMPANY, active), {"expired": active})
		self.assertFalse(services.service_enabled(COMPANY, "access_codes"))
		for code in codes:
			self.assertEqual(frappe.db.get_value("Access Code", code.name, "status"), "Expired")  # kept
			self.assertIn("switched off", frappe.db.get_value("Access Code", code.name, "cancel_reason") or "")


class TestRentalDefaults(ServicesBase):
	kind = "rental"

	def test_a_rental_tenant_has_no_access_codes_fines_or_move_out(self):
		services.apply_defaults(COMPANY, "rental")
		for code in ("access_codes", "fines", "move_out"):
			self.assertFalse(services.entitled(code), code)
			self.assertFalse(services.service_enabled(COMPANY, code), code)
		state = services.state(COMPANY)
		self.assertFalse(state["access_codes"]["entitled"])

	def test_an_estate_switch_cannot_turn_on_a_service_it_is_not_entitled_to(self):
		services.apply_defaults(COMPANY, "rental")  # as provisioning does: the rental type starts with these services off
		settings = frappe.get_doc("Estate Settings", COMPANY)
		settings.service_access_codes = 1
		with self.assertRaises(services.ServiceOff):
			settings.save()
		frappe.db.set_value("Estate Settings", COMPANY, "service_access_codes", 1)  # even a database edit
		self.assertFalse(services.service_enabled(COMPANY, "access_codes"))

	def test_a_rental_site_refuses_the_gate(self):
		frappe.local.request = frappe._dict(path="/api/method/estate_ops.gate.redeem_key")
		frappe.local.form_dict = frappe._dict()
		try:
			with self.assertRaises(services.ServiceOff):
				services.before_request()
		finally:
			frappe.local.request = None
