"""Vacant-unit charges, per unit only (spec §8, decision 41): VB-01 to VB-12. No estate switch; a unit with no amount is never charged."""

from unittest.mock import patch

import frappe
from frappe.utils import add_months, get_first_day, today

from estate_ops.billing import monthly
from estate_ops.billing.setup import setup_billing
from estate_ops.billing.test_billing import Base
from estate_ops.estate_ops.report.vacant_units import vacant_units
from estate_ops.utils.address import unit_address
from estate_ops.utils.estate_test_fixtures import add_occupant, make_contact, make_customer, make_unit, set_estate_setting, unique_phone
from estate_ops.whatsapp import notify

ITEM = "Vacant unit charge"


class VacantBase(Base):
	def setUp(self):
		super().setUp()
		setup_billing(self.company)
		self.owner = make_customer(f"Owner {frappe.generate_hash(length=6)}")
		self.vacant = make_unit(self.company, unit_type="Standalone", building_type="Standalone", owner_customer=self.owner.name)

	def charge(self, unit=None, amount=5000, reason="Owner away"):
		doc = frappe.get_doc("Unit", (unit or self.vacant).name)
		doc.vacant_charge, doc.vacant_charge_note = amount, reason
		doc.save(ignore_permissions=True)
		return doc

	def run_billing(self):
		return monthly.generate_monthly_invoices(self.company)

	def invoices(self, unit=None):
		return frappe.get_all("Sales Invoice", filters={"unit": (unit or self.vacant).name, "docstatus": 1}, fields=["name", "customer", "grand_total", "charge_kind"])

	def user(self, role):
		email = f"vb.{role.lower().replace(' ', '')}.{frappe.generate_hash(length=5)}@example.com"
		frappe.get_doc({"doctype": "User", "email": email, "first_name": role, "send_welcome_email": 0, "roles": [{"role": role}]}).insert(ignore_permissions=True)
		return email


class TestVacantCharge(VacantBase):
	def test_vb01_no_amount_is_not_billed_and_is_listed_as_vacant(self):  # VB-01
		out = self.run_billing()
		self.assertEqual(self.invoices(), [])
		self.assertIn(f"{unit_address(self.vacant.name)}: vacant, not billed", out["exceptions"])

	def test_vb02_an_amount_bills_the_owner_exactly_that(self):  # VB-02
		self.charge()
		out = self.run_billing()
		(inv,) = self.invoices()
		self.assertEqual((inv.customer, inv.grand_total), (self.owner.name, 5000))
		self.assertEqual(frappe.db.get_value("Sales Invoice Item", {"parent": inv.name}, "item_code"), ITEM)
		self.assertIn(f"{unit_address(self.vacant.name)}: Vacant – billed to owner", out["exceptions"])

	def test_vb03_a_household_arrives_the_charge_stops_and_the_amount_stays(self):  # VB-03
		self.charge()
		add_occupant(frappe.get_doc("Unit", self.vacant.name), make_contact("Newcomer", unique_phone()), make_customer(f"New {frappe.generate_hash(length=5)}"), role="Primary Resident", is_primary=1)
		self.run_billing()
		self.assertNotIn(ITEM, [frappe.db.get_value("Sales Invoice Item", {"parent": i.name}, "item_code") for i in self.invoices()])
		self.assertEqual(frappe.db.get_value("Unit", self.vacant.name, "vacant_charge"), 5000)

	def test_vb04_a_change_needs_a_reason_and_is_logged(self):  # VB-04
		with self.assertRaisesRegex(frappe.ValidationError, "reason"):
			self.charge(reason="")
		doc = self.charge(reason="Owner away")
		doc = self.charge(amount=7000, reason="Raised")
		with self.assertRaisesRegex(frappe.ValidationError, "reason"):
			self.charge(amount=8000, reason="Raised")  # same reason again is not a reason for this change
		log = [(r.old_amount, r.new_amount, r.reason, r.changed_by) for r in frappe.get_doc("Unit", doc.name).vacant_charge_log]
		self.assertEqual(log, [(0, 5000, "Owner away", "Administrator"), (5000, 7000, "Raised", "Administrator")])

	def test_vb05_estate_office_and_accountant_cannot_set_it_but_the_estate_manager_can(self):  # VB-05
		for role in ("Estate Office", "Finance Office"):
			frappe.set_user(self.user(role))
			with self.assertRaises(frappe.PermissionError):
				doc = frappe.get_doc("Unit", self.vacant.name)
				doc.vacant_charge, doc.vacant_charge_note = 5000, "x"
				doc.flags.ignore_permissions = True  # even where the desk would let them save the unit
				doc.save()
			frappe.set_user("Administrator")
		frappe.set_user(self.user("Estate Administrator"))
		self.charge()
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Unit", self.vacant.name, "vacant_charge"), 5000)

	def test_vb06_no_owner_or_an_archived_owner_is_not_billed_and_is_listed(self):  # VB-06
		no_owner = make_unit(self.company, unit_type="Flat", building_type="Flats")
		self.charge(no_owner)
		archived = make_unit(self.company, unit_type="Standalone", building_type="Standalone", owner_customer=make_customer(f"Gone {frappe.generate_hash(length=5)}").name)
		frappe.db.set_value("Customer", frappe.db.get_value("Building", archived.building, "owner_customer"), "moved_out", 1)
		self.charge(archived)
		out = self.run_billing()
		for unit in (no_owner, archived):
			self.assertEqual(self.invoices(unit), [])
			self.assertIn(f"{unit_address(unit.name)}: No billable owner", out["exceptions"])

	def test_vb07_a_rerun_never_bills_the_month_twice_even_after_a_household_arrives(self):  # VB-07
		self.charge()
		self.run_billing()
		for grace in (1, 0):
			set_estate_setting(self, self.company, enable_arrival_grace=grace, lifecycle_change_reason="Test")
			if not frappe.db.get_value("Unit", self.vacant.name, "occupant"):
				add_occupant(frappe.get_doc("Unit", self.vacant.name), make_contact("Late", unique_phone()), make_customer(f"Late {frappe.generate_hash(length=5)}"), role="Primary Resident", is_primary=1)
			self.run_billing()
			items = [frappe.db.get_value("Sales Invoice Item", {"parent": i.name}, "item_code") for i in self.invoices()]
			self.assertEqual(items.count(ITEM), 1)
			self.assertEqual(items.count("Monthly estate dues"), 0)  # the arrival month's dues are not billed on top of the owner's charge

	def test_vb08_a_short_let_unit_is_never_vacant(self):  # VB-08
		frappe.db.set_value("Unit", self.vacant.name, "is_short_let", 1)
		frappe.db.set_value("Unit", self.vacant.name, "vacant_charge", 5000)
		self.run_billing()
		self.assertEqual(self.invoices(), [])

	def test_vb09_access_code_lawma_and_levy_are_not_billed_on_a_vacant_unit(self):  # VB-09
		self.charge()
		lines = monthly.fee_lines(frappe.get_doc("Unit", self.vacant.name), frappe.get_doc("Estate Settings", self.company))
		self.assertEqual([(l["item"], l["billed_party"], l["charge_kind"]) for l in lines], [(ITEM, "Owner", "Estate")])
		self.run_billing()
		self.assertEqual([frappe.db.get_value("Sales Invoice Item", {"parent": i.name}, "item_code") for i in self.invoices()], [ITEM])  # no LAWMA, access code or dues invoice

	def test_vb10_the_move_out_month_is_not_billed_to_the_owner(self):  # VB-10
		self.run_billing()  # the occupied month: dues to the household
		unit = self.unit
		frappe.db.set_value("Building", unit.building, "owner_customer", self.owner.name)
		self.assertTrue(self.invoices(unit))
		for row in frappe.get_doc("Unit", unit.name).occupants:
			frappe.db.set_value("Unit Occupant", row.name, "active_to", add_months(today(), -1))
		frappe.db.set_value("Unit", unit.name, {"occupant": None, "status": "Vacant", "vacant_charge": 5000})
		before = len(self.invoices(unit))
		self.run_billing()  # the same month again, now vacant
		self.assertEqual(len(self.invoices(unit)), before)
		next_month = add_months(get_first_day(today()), 1)
		monthly.generate_monthly_invoices(self.company, next_month)
		self.assertEqual(len(self.invoices(unit)), before + 1)

	def test_vb11_with_notifications_off_the_invoice_is_raised_and_no_message_goes(self):  # VB-11
		set_estate_setting(self, self.company, notifications_enabled=0)
		self.charge()
		with patch("estate_ops.whatsapp.notify.client.send_template_message") as tmpl, patch.object(frappe, "sendmail") as mail:
			self.run_billing()
		self.assertEqual(len(self.invoices()), 1)
		tmpl.assert_not_called()
		mail.assert_not_called()

	def test_vb12_the_vacant_units_report(self):  # VB-12
		self.charge()
		self.run_billing()
		_columns, rows = vacant_units.execute()
		row = [r for r in rows if r["unit"] == self.vacant.name][0]
		self.assertEqual((row["owner"], row["vacant_charge"], row["last_billed"], row["result"]), (self.owner.name, 5000, get_first_day(today()).strftime("%B %Y"), "Vacant – billed to owner"))
		self.assertEqual({r.role for r in frappe.get_doc("Report", "Vacant units").roles}, {"Estate Administrator", "Estate President", "System Manager", "Finance Office"})

	def test_a_flagged_building_is_never_charged(self):
		flagged = make_unit(self.company, unit_type="Flat", building_type="Flats")
		frappe.db.set_value("Building", flagged.building, "occupant_services_only", 1)
		self.charge(flagged)
		self.run_billing()
		self.assertEqual(self.invoices(flagged), [])

	def plot(self):
		building = frappe.get_doc({"doctype": "Building", "building_name": f"Plot {frappe.generate_hash(length=5)}", "company": self.company, "building_type": "Undeveloped plot", "owner_customer": self.owner.name}).insert(ignore_permissions=True)
		return frappe.get_doc({"doctype": "Unit", "unit_name": f"Plot unit {frappe.generate_hash(length=5)}", "company": self.company, "building": building.name, "unit_type": "Plot"}).insert(ignore_permissions=True)

	def test_a_plot_is_charged_only_when_an_amount_is_set(self):
		blank, charged = self.plot(), self.plot()
		self.charge(charged, amount=3000, reason="Plot service charge")
		self.run_billing()
		self.assertEqual(self.invoices(blank), [])
		(inv,) = self.invoices(charged)
		self.assertEqual((inv.customer, inv.grand_total), (self.owner.name, 3000))
		self.assertIn(charged.name, [r["unit"] for r in vacant_units.execute()[1]])

	def test_the_old_per_charge_rule_bills_nothing(self):
		settings = frappe.get_doc("Estate Settings", self.company)
		for row in settings.default_charges:
			row.if_unit_vacant = "Bill the owner"
		self.assertEqual(monthly.fee_lines(frappe.get_doc("Unit", self.vacant.name), settings), [])
