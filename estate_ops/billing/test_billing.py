"""Phase 4: suspension and reactivation, payment allocation, the monthly invoice job,
the LAWMA process, reminders, levy runs and the per-Unit owner escalation."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_months, get_first_day, getdate, today

from estate_ops.billing import allocation, levy, lawma, monthly, reminders, suspension
from estate_ops.billing.setup import setup_billing
from estate_ops.utils import account_status as status_mod
from estate_ops.utils.address import unit_address
from estate_ops.utils.estate_test_fixtures import (
	add_occupant, make_company, make_contact, make_customer, make_invoice, make_unit, pay_invoice, set_estate_setting, unique_phone,
)
from estate_ops.whatsapp import notify

COMMIT = patch.object(frappe.db, "commit")  # jobs commit; tests must roll back cleanly


def first_of(ago):
	return get_first_day(add_months(today(), -ago))


COMPANY = "Phase4 Billing Test Co"


class Base(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		# Its own estate: the shared test company holds hundreds of leftover units, and the
		# jobs under test work on every unit of a company.
		make_company(COMPANY)
		frappe.db.commit()

	def setUp(self):
		COMMIT.start()
		self.addCleanup(COMMIT.stop)
		self.company = COMPANY
		self.customer = make_customer(f"Bill {frappe.generate_hash(length=6)}")
		self.contact = make_contact("Resi", unique_phone())
		self.unit = make_unit(self.company, unit_type="Standalone", building_type="Standalone")
		add_occupant(self.unit, self.contact, self.customer, role="Primary Resident", is_primary=1)
		set_estate_setting(self, self.company, billing_enabled=1, notifications_enabled=1)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def bill(self, ago, kind="Estate", amount=1000, customer=None, unit=None):
		return make_invoice(self.company, (customer or self.customer).name, (unit or self.unit).name, first_of(ago), amount, kind)

	def three_months(self):
		return [self.bill(2), self.bill(1), self.bill(0)]


class TestSuspension(Base):
	def make_code(self):
		from estate_ops.access.service import create_code

		return create_code(self.unit.name, "Plumber", "Standard", 60, 1, issued_by="Administrator")

	def test_three_months_suspends_cancels_codes_and_blocks_new_ones(self):
		code = self.make_code()
		self.three_months()
		with patch("estate_ops.billing.reminders.send_suspended") as notice:
			self.assertEqual(suspension.evaluate_unit(self.unit.name), "suspended")
		record = status_mod.open_suspension(self.unit.name)
		self.assertTrue(record)
		self.assertEqual(frappe.db.get_value("Access Code", code.name, ["status", "cancel_reason"], as_dict=True), {"status": "Cancelled", "cancel_reason": "Account on hold"})
		self.assertEqual(frappe.db.get_value("Unit Suspension", record.name, ["balance_at_suspension", "required_payment", "codes_cancelled"], as_dict=True),
			{"balance_at_suspension": 3000, "required_payment": 1500, "codes_cancelled": 1})
		notice.assert_called_once()
		from estate_ops.access import service

		occ = service.get_occupancy(self.contact.name, self.customer.name)
		self.assertIn("suspended", service.refusal_for_standard(occ))
		self.assertIn("suspended", service.refusal_for_special(frappe._dict(occ, can_generate_special_codes=1)))

	def test_two_months_does_not_suspend(self):
		self.bill(1)
		self.bill(0)
		self.assertEqual(suspension.evaluate_unit(self.unit.name), "")
		self.assertIsNone(status_mod.open_suspension(self.unit.name))

	def test_paying_half_restores_services_without_restoring_codes(self):
		code = self.make_code()
		invoices = self.three_months()
		with patch("estate_ops.billing.reminders.send_suspended"):
			suspension.evaluate_unit(self.unit.name)
		pay_invoice(invoices[0], 400)  # below the 1,500 needed
		self.assertEqual(suspension.evaluate_unit(self.unit.name), "")
		self.assertEqual(status_mod.get_customer_account_status(self.customer.name, self.unit.name)["status"], "Suspended")
		pay_invoice(invoices[1], 1000)  # 1,400 paid; still short
		self.assertEqual(suspension.evaluate_unit(self.unit.name), "")
		with patch("estate_ops.billing.reminders.send_restored") as notice:
			pay_invoice(invoices[2], 100)  # 1,500 reached: the payment hook restores the unit
		notice.assert_called_once()
		self.assertIsNone(status_mod.open_suspension(self.unit.name))
		self.assertEqual(frappe.db.get_value("Access Code", code.name, "status"), "Cancelled")  # not brought back
		state = status_mod.get_customer_account_status(self.customer.name, self.unit.name)
		self.assertNotEqual(state["status"], "Suspended")  # not re-suspended in the same month
		self.assertTrue(status_mod.restored_this_month(self.unit.name))
		# no late fee: nothing was added to the account
		self.assertEqual(frappe.db.count("Sales Invoice", {"customer": self.customer.name, "docstatus": 1}), 3)

	def test_billing_continues_and_no_late_fee_while_suspended(self):
		self.three_months()
		with patch("estate_ops.billing.reminders.send_suspended"):
			suspension.evaluate_unit(self.unit.name)
		self.bill(-1)  # next month's bill is still raised
		state = status_mod.get_customer_account_status(self.customer.name, self.unit.name)
		self.assertEqual(state["status"], "Suspended")

	def test_payment_hook_restores(self):
		invoices = self.three_months()
		with patch("estate_ops.billing.reminders.send_suspended"):
			suspension.evaluate_unit(self.unit.name)
		entry = pay_invoice(invoices[0], 1000)
		pay_invoice(invoices[1], 500)
		with patch("estate_ops.billing.reminders.send_restored"):
			suspension.on_payment(entry)
		self.assertIsNone(status_mod.open_suspension(self.unit.name))

	def test_gate_cancels_a_code_of_a_suspended_unit_as_a_safety_net(self):
		from estate_ops.access import gate

		code = self.make_code()
		self.three_months()  # nobody has run the monthly job yet
		doc = frappe.get_doc("Access Code", code.name)
		self.assertTrue(gate._cancel_if_on_hold(doc))
		self.assertEqual(frappe.db.get_value("Access Code", code.name, "cancel_reason"), "Account on hold")

	def test_monthly_check_only_runs_for_enabled_estates(self):
		self.three_months()
		set_estate_setting(self, self.company, billing_enabled=0)
		suspension.run_monthly_check()
		self.assertIsNone(status_mod.open_suspension(self.unit.name))

	def test_override_prevents_automatic_records(self):
		self.three_months()
		frappe.db.set_value("Customer", self.customer.name, "estate_status_override", "Force Active")
		self.assertEqual(suspension.evaluate_unit(self.unit.name), "")


class TestAllocation(Base):
	def pay_unallocated(self, amount, template):
		from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

		entry = get_payment_entry("Sales Invoice", template.name)
		entry.references = []
		entry.paid_amount = entry.received_amount = amount
		cash = frappe.db.get_value("Company", self.company, "default_cash_account") or frappe.db.get_value("Account", {"company": self.company, "account_type": ["in", ["Cash", "Bank"]], "is_group": 0}, "name")
		entry.paid_to, entry.reference_no, entry.reference_date = cash, "T", today()
		entry.insert(ignore_permissions=True)
		return entry

	def test_unallocated_payment_goes_oldest_estate_first_then_lawma(self):
		lawma_old = self.bill(3, kind="LAWMA", amount=700)
		estate_new = self.bill(1, amount=1000)
		estate_old = self.bill(2, amount=1000)
		entry = self.pay_unallocated(2500, lawma_old)
		names = [r.reference_name for r in entry.references]
		self.assertLess(names.index(estate_old.name), names.index(estate_new.name))
		self.assertLess(names.index(estate_new.name), names.index(lawma_old.name))
		allocated = {r.reference_name: r.allocated_amount for r in entry.references}
		self.assertEqual(allocated[estate_old.name], 1000)
		self.assertEqual(allocated[estate_new.name], 1000)
		self.assertEqual(allocated[lawma_old.name], 500)

	def test_payment_for_a_specific_invoice_settles_that_invoice(self):
		target = self.bill(0, kind="LAWMA", amount=700)
		self.bill(2, amount=1000)  # older estate invoice must not be touched
		entry = pay_invoice(target, 700)
		self.assertEqual([r.reference_name for r in entry.references], [target.name])


class TestMonthlyJob(Base):
	def setUp(self):
		super().setUp()
		setup_billing(self.company)

	def invoices(self, unit=None):
		return frappe.get_all("Sales Invoice", filters={"unit": (unit or self.unit).name, "docstatus": 1}, fields=["name", "customer", "charge_kind", "grand_total", "due_date", "billing_month"], order_by="charge_kind")

	def test_setup_seeds_defaults_and_lawma_liability_account(self):
		settings = frappe.get_doc("Estate Settings", self.company)
		amounts = {(r.item, r.unit_type): r.amount for r in settings.default_charges}
		self.assertEqual(amounts[("Monthly estate dues", "Standalone")], 15000)
		self.assertEqual(amounts[("Monthly estate dues", "Terrace unit")], 15000)
		self.assertEqual(amounts[("Monthly estate dues", "Flat")], 10000)
		self.assertEqual(amounts[("LAWMA Fee", "Flat")], 7000)
		self.assertEqual(amounts[("Access Code Service", "Standalone")], 1000)
		lawma_item = frappe.get_doc("Item", "LAWMA Fee")
		income = [d.income_account for d in lawma_item.item_defaults if d.company == self.company][0]
		self.assertEqual(frappe.db.get_value("Account", income, "root_type"), "Liability")

	def test_two_invoices_per_unit_lawma_separate_and_due_first_of_next_month(self):
		out = monthly.generate_monthly_invoices(self.company)
		rows = self.invoices()
		self.assertEqual([r.charge_kind for r in rows], ["Estate", "LAWMA"])
		estate, lawma_inv = rows
		self.assertEqual(estate.grand_total, 16000)  # dues + access code
		self.assertEqual(lawma_inv.grand_total, 7000)
		month = get_first_day(today())
		self.assertEqual(getdate(estate.billing_month), month)
		self.assertEqual(getdate(estate.due_date), add_months(month, 1))
		self.assertGreaterEqual(out["created"], 2)

	def test_rerun_is_safe(self):
		monthly.generate_monthly_invoices(self.company)
		before = len(self.invoices())
		out = monthly.generate_monthly_invoices(self.company)
		self.assertEqual(len(self.invoices()), before)
		self.assertGreaterEqual(out["existing"], 2)

	def test_a_rerun_never_bills_the_same_charge_again_to_someone_else(self):
		"""Per unit, month and charge, whoever was billed (spec §8 rule 8)."""
		monthly.generate_monthly_invoices(self.company)
		before = len(self.invoices())
		unit = frappe.get_doc("Unit", self.unit.name)
		unit.append("charge_settings", {"fee": "Monthly estate dues", "billed_party": "Owner", "active": 1, "reason": "landlord pays dues"})
		unit.save(ignore_permissions=True)
		monthly.generate_monthly_invoices(self.company)
		self.assertEqual(len(self.invoices()), before)
		month = get_first_day(today())
		done = monthly.already_billed(self.unit.name, month)
		self.assertIn("Monthly estate dues", done)
		self.assertIn("Vacant unit charge", done)  # counted as the same charge
		self.assertEqual(monthly.already_billed(self.unit.name, add_months(month, 1)), set())

	def test_flat_pays_ten_thousand_dues(self):
		flat = make_unit(self.company, unit_type="Flat", building_type="Flats")
		other = make_customer(f"Flat {frappe.generate_hash(length=5)}")
		add_occupant(flat, make_contact("Flatty", unique_phone()), other, role="Primary Resident", is_primary=1)
		monthly.generate_monthly_invoices(self.company)
		estate = [r for r in self.invoices(flat) if r.charge_kind == "Estate"][0]
		self.assertEqual(estate.grand_total, 11000)

	def test_unit_override_amount_and_waiver(self):
		unit = frappe.get_doc("Unit", self.unit.name)
		unit.append("charge_settings", {"fee": "Monthly estate dues", "amount_override": 12000, "active": 1, "reason": "agreed discount"})
		unit.append("charge_settings", {"fee": "Access Code Service", "waive": 1, "active": 1})
		unit.save(ignore_permissions=True)
		self.assertTrue(unit.charge_settings[0].set_by)
		monthly.generate_monthly_invoices(self.company)
		estate = [r for r in self.invoices() if r.charge_kind == "Estate"][0]
		self.assertEqual(estate.grand_total, 12000)

	def test_owner_billed_fee_goes_to_the_unit_owner(self):
		landlord = make_customer(f"Owner {frappe.generate_hash(length=5)}")
		unit = make_unit(self.company, unit_type="Terrace unit", building_type="Terrace", owner_customer=landlord.name)
		tenant = make_customer(f"Tenant {frappe.generate_hash(length=5)}")
		add_occupant(unit, make_contact("Ten", unique_phone()), tenant, role="Primary Resident", is_primary=1)
		unit = frappe.get_doc("Unit", unit.name)
		unit.append("charge_settings", {"fee": "Monthly estate dues", "billed_party": "Owner", "active": 1, "reason": "landlord pays dues"})
		unit.save(ignore_permissions=True)
		monthly.generate_monthly_invoices(self.company)
		by_customer = {r.customer: r.grand_total for r in self.invoices(unit) if r.charge_kind == "Estate"}
		self.assertEqual(by_customer[landlord.name], 15000)
		self.assertEqual(by_customer[tenant.name], 1000)

	def test_owner_occupier_gets_one_account(self):
		unit = make_unit(self.company, unit_type="Terrace unit", building_type="Terrace", owner_customer=self.customer.name)
		unit.reload()
		other = frappe.get_doc("Unit", unit.name)
		add_occupant(other, make_contact("Own", unique_phone()), self.customer, role="Primary Resident", is_primary=1)
		other.reload()
		self.assertTrue(other.owner_occupied)
		other.append("charge_settings", {"fee": "Monthly estate dues", "billed_party": "Owner", "active": 1})
		other.save(ignore_permissions=True)
		monthly.generate_monthly_invoices(self.company)
		estate = [r for r in self.invoices(other) if r.charge_kind == "Estate"]
		self.assertEqual(len(estate), 1)
		self.assertEqual(estate[0].grand_total, 16000)

	def test_vacant_unit_is_listed_as_an_exception_not_billed(self):
		vacant = make_unit(self.company, unit_type="Standalone", building_type="Standalone")
		out = monthly.generate_monthly_invoices(self.company)
		self.assertEqual(self.invoices(vacant), [])
		self.assertTrue(any(unit_address(vacant.name) in e for e in out["exceptions"]))

	def test_job_does_nothing_when_billing_is_off(self):
		set_estate_setting(self, self.company, billing_enabled=0)
		monthly.run_for_enabled_estates()
		self.assertEqual(self.invoices(), [])

	def test_issue_notice_is_suppressed_by_the_master_switch(self):
		set_estate_setting(self, self.company, notifications_enabled=0, wa_template_invoice_issued="inv")
		monthly.generate_monthly_invoices(self.company)
		invoices = self.invoices()
		self.assertTrue(invoices)
		with notify.bulk():  # the monthly job's queued notices carry bulk_run=True (notify._enqueue)
			for inv in invoices:
				notify.send_invoice_issued(inv.name)
		for inv in invoices:  # each one is logged as held, not just any invoice notice on the site
			self.assertTrue(frappe.db.exists("Estate Notification Log", {"template_key": "invoice_issued", "status": notify.SUPPRESSED,
				"reference_doctype": "Sales Invoice", "reference_name": inv.name}), inv.name)


class TestLawma(Base):
	def setUp(self):
		super().setUp()
		self.manager = frappe.get_doc({"doctype": "User", "email": f"em.{frappe.generate_hash(length=5)}@example.com", "first_name": "Em", "send_welcome_email": 0, "roles": [{"role": "Estate Administrator"}]}).insert(ignore_permissions=True)

	def day(self, n):
		return get_first_day(today()).replace(day=n)

	def test_defaulter_recorded_on_the_first_and_only_manager_emailed(self):
		inv = self.bill(0, kind="LAWMA", amount=7000)  # due today
		first = get_first_day(today())
		with patch("estate_ops.whatsapp.notify.frappe.sendmail") as mail, patch.object(lawma, "estate_managers", return_value=[self.manager.name]):
			lawma.process_company(self.company, first)
		rec = frappe.get_all("LAWMA Defaulter", filters={"invoice": inv.name}, fields=["*"])[0]
		self.assertEqual((rec.customer, rec.amount, rec.listed_on), (self.customer.name, 7000, first))
		recipients = [c.kwargs["recipients"] for c in mail.call_args_list if "LAWMA defaulters" in c.kwargs.get("subject", "")]
		self.assertEqual(recipients, [[self.manager.name]])

	def test_residents_get_a_reminder_each_day_for_the_first_week_then_stop(self):
		inv = self.bill(0, kind="LAWMA", amount=7000)
		lawma.record_defaulters(self.company, get_first_day(today()))
		sent = []
		with patch.object(notify, "send", side_effect=lambda *a, **k: sent.append(a) or {"whatsapp": "sent", "email": "none"}), patch.object(lawma, "estate_managers", return_value=[]):
			for n in (1, 2, 7, 8, 9):
				lawma.process_company(self.company, self.day(n))
		reminders_sent = [a for a in sent if a[0] == "lawma_reminder"]
		self.assertEqual(len(reminders_sent), 3)  # days 1, 2 and 7
		self.assertEqual(reminders_sent[0][3], [status_mod.month_label(frappe.db.get_value("Sales Invoice", inv.name, "billing_month")), notify.money(7000)])

	def test_payment_stops_reminders_and_is_reported_once(self):
		inv = self.bill(0, kind="LAWMA", amount=7000)
		lawma.record_defaulters(self.company, get_first_day(today()))
		pay_invoice(inv, 7000)
		with patch.object(lawma, "estate_managers", return_value=[self.manager.name]), patch("estate_ops.whatsapp.notify.frappe.sendmail") as mail, patch.object(notify, "send") as send:
			lawma.process_company(self.company, self.day(2))
			lawma.process_company(self.company, self.day(3))
		self.assertEqual([c for c in send.call_args_list if c.args[0] == "lawma_reminder"], [])
		paid_mails = [c for c in mail.call_args_list if "have paid" in c.kwargs.get("subject", "")]
		self.assertEqual(len(paid_mails), 1)
		self.assertTrue(frappe.db.get_value("LAWMA Defaulter", {"invoice": inv.name}, "paid_on"))

	def test_final_list_on_the_eighth(self):
		self.bill(0, kind="LAWMA", amount=7000)
		lawma.record_defaulters(self.company, get_first_day(today()))
		with patch.object(lawma, "estate_managers", return_value=[self.manager.name]), patch("estate_ops.whatsapp.notify.frappe.sendmail") as mail, patch.object(notify, "send"):
			lawma.process_company(self.company, self.day(8))
		self.assertEqual(len([c for c in mail.call_args_list if "Final LAWMA" in c.kwargs.get("subject", "")]), 1)

	def test_lawma_never_suspends(self):
		for ago in (2, 1, 0):
			self.bill(ago, kind="LAWMA", amount=7000)
		self.assertEqual(suspension.evaluate_unit(self.unit.name), "")

	def test_master_switch_holds_back_manager_emails(self):
		set_estate_setting(self, self.company, notifications_enabled=0)
		self.bill(0, kind="LAWMA", amount=7000)
		with patch("estate_ops.whatsapp.notify.frappe.sendmail") as mail, patch.object(lawma, "estate_managers", return_value=[self.manager.name]):
			lawma.process_company(self.company, get_first_day(today()))
		mail.assert_not_called()
		self.assertTrue(frappe.db.exists("Estate Notification Log", {"template_key": "lawma_list", "status": notify.SUPPRESSED}))

	def test_only_estate_managers_are_recipients(self):
		managers = lawma.estate_managers(self.company)
		self.assertIn(self.manager.name, managers)
		self.assertNotIn("Administrator", managers)

	def test_report_is_estate_manager_only(self):
		from estate_ops.estate_ops.report.lawma_defaulters.lawma_defaulters import execute

		frappe.set_user(self.manager.name)
		execute({})
		frappe.set_user("Administrator")
		other = frappe.get_doc({"doctype": "User", "email": f"eo.{frappe.generate_hash(length=5)}@example.com", "first_name": "Eo", "send_welcome_email": 0, "roles": [{"role": "Estate Office"}]}).insert(ignore_permissions=True)
		frappe.set_user(other.name)
		with self.assertRaises(frappe.PermissionError):
			execute({})


class TestReminders(Base):
	def capture(self):
		sent = []
		return sent, patch.object(notify, "send", side_effect=lambda *a, **k: sent.append((a, k)) or {"whatsapp": "sent", "email": "none"})

	def test_overdue_reminder_lists_months_services_and_date(self):
		self.bill(1, amount=1000)
		self.bill(0, amount=1000)
		sent, p = self.capture()
		with p:
			count = reminders.send_overdue_reminders(self.company, get_first_day(today()))  # the 1st: a reminder day
		self.assertEqual(count, 1)
		args, kwargs = sent[0]
		self.assertEqual(args[0], "overdue_notice")
		params = args[3]
		self.assertEqual(params[0], unit_address(self.unit.name))
		self.assertIn(status_mod.month_label(first_of(1)), params[1])
		self.assertEqual(params[2], notify.money(2000))
		self.assertIn(str(add_months(first_of(0), 1).year), params[3])
		self.assertIn("access codes", kwargs["email_body"])

	def test_no_reminder_off_schedule_or_when_not_in_grace(self):
		self.bill(0)
		sent, p = self.capture()
		with p:
			self.assertEqual(reminders.send_overdue_reminders(self.company, get_first_day(today()).replace(day=10)), 0)
		self.assertEqual(sent, [])

	def test_reminder_days_are_configurable(self):
		set_estate_setting(self, self.company, overdue_reminder_days="10")
		self.assertTrue(reminders.overdue_day(self.company, get_first_day(today()).replace(day=10)))
		self.assertFalse(reminders.overdue_day(self.company, get_first_day(today()).replace(day=1)))

	def test_pre_due_only_in_the_last_week_and_not_when_credit_covers_it(self):
		next_first = add_months(get_first_day(today()), 1)
		self.bill(-1, amount=1000)  # falls due on the 1st of the month after next? no: bill() ago=-1 -> due next month's 1st
		last = add_months(get_first_day(today()), 1) - frappe.utils.datetime.timedelta(days=1)
		sent, p = self.capture()
		with p:
			self.assertEqual(reminders.send_pre_due_reminders(self.company, last.replace(day=10) if last.day > 10 else last), 0)
			self.assertEqual(reminders.send_pre_due_reminders(self.company, last), 1)
		self.assertEqual(sent[0][0][0], "pre_due_reminder")
		self.assertEqual(sent[0][0][3][0], notify.money(1000))

	def test_the_suspended_notice_is_held_and_the_restored_one_is_not(self):
		"""Spec 9a rows 10 and 17b: Suspended is automated; Restored follows a payment or a staff action."""
		set_estate_setting(self, self.company, notifications_enabled=0, wa_template_suspended="susp", wa_template_restored="rest")
		state = {"months_owed": 3, "total_owed": 3000}
		reminders.send_suspended(self.unit.name, self.customer.name, state, 1500)
		reminders.send_restored(self.unit.name, self.customer.name, state)
		held = lambda key: frappe.db.exists("Estate Notification Log", {"template_key": key, "status": notify.SUPPRESSED, "reference_name": ["like", f"{self.unit.name}%"]})
		self.assertTrue(held("account_suspended"))
		self.assertFalse(held("services_restored"))


class TestOwnersAndAddresses(Base):
	def test_escalation_goes_to_the_units_own_owner(self):
		from estate_ops.portal import escalation

		landlord = make_customer(f"Owner {frappe.generate_hash(length=5)}")
		owner_contact = make_contact("Landlord", unique_phone())
		unit = make_unit(self.company, unit_type="Terrace unit", building_type="Terrace", owner_customer=landlord.name, owner_contact=owner_contact.name)
		with patch.object(notify, "send", return_value={"whatsapp": "sent", "email": "none"}) as send:
			self.assertTrue(escalation.notify_owner(unit.name))
		self.assertEqual(send.call_args.args[2], owner_contact.name)

	def test_nothing_is_copied_from_the_building_and_a_units_owner_brings_their_own_contact(self):
		"""Decision 43: a building owned as a whole covers its units; an owner on a unit gets their own contact."""
		from estate_ops.utils import ownership

		owner = make_customer(f"BO {frappe.generate_hash(length=5)}")
		contact = make_contact("BOC", unique_phone())
		contact.append("links", {"link_doctype": "Customer", "link_name": owner.name})
		contact.save(ignore_permissions=True)

		def house(**values):
			return frappe.get_doc({"doctype": "Building", "building_name": f"House {frappe.generate_hash(length=4)}", "company": self.company,
				"building_type": "Terrace", **values}).insert(ignore_permissions=True)

		def unit(building, **values):
			return frappe.get_doc({"doctype": "Unit", "unit_name": f"U {frappe.generate_hash(length=5)}", "company": self.company,
				"building": building.name, "unit_type": "Terrace unit", **values}).insert(ignore_permissions=True)

		whole = house(owner_customer=owner.name, owner_contact=contact.name)
		covered = unit(whole)
		self.assertEqual((covered.owner_customer, covered.owner_contact), (None, None))
		self.assertEqual(ownership.effective_owner(covered.name), (owner.name, contact.name))
		with self.assertRaisesRegex(frappe.ValidationError, "owned as a whole"):
			unit(whole, owner_customer=owner.name)
		separate = unit(house(), owner_customer=owner.name)
		self.assertEqual(separate.owner_contact, contact.name)

	def test_owner_occupied_follows_the_units_owner(self):
		owner = make_customer(f"OO {frappe.generate_hash(length=5)}")
		unit = make_unit(self.company, unit_type="Terrace unit", building_type="Terrace", owner_customer=owner.name)
		add_occupant(unit, make_contact("Occ", unique_phone()), owner, role="Primary Resident", is_primary=1)
		self.assertTrue(frappe.db.get_value("Unit", unit.name, "owner_occupied"))
		tenant_unit = make_unit(self.company, unit_type="Terrace unit", building_type="Terrace", owner_customer=owner.name)
		add_occupant(tenant_unit, make_contact("Ten", unique_phone()), self.customer.name and make_customer(f"T {frappe.generate_hash(length=5)}"), role="Primary Resident", is_primary=1)
		self.assertFalse(frappe.db.get_value("Unit", tenant_unit.name, "owner_occupied"))

	def test_addresses(self):
		standalone = make_unit(self.company, unit_type="Standalone", building_type="Standalone")
		bname = frappe.db.get_value("Unit", standalone.name, "building")
		self.assertEqual(unit_address(standalone.name), bname)
		terrace = make_unit(self.company, unit_type="Terrace unit", building_type="Terrace", unit_label="Unit 2")
		self.assertEqual(unit_address(terrace.name), f"{frappe.db.get_value('Unit', terrace.name, 'building')}, Unit 2")
		flat = make_unit(self.company, unit_type="Flat", building_type="Flats", unit_label="Flat 2")
		self.assertTrue(unit_address(flat.name).endswith(", Flat 2"))

	def test_type_migration_patch(self):
		from estate_ops.patches.billing_types_and_unit_owners import BUILDING_TYPES, UNIT_TYPES

		self.assertEqual(BUILDING_TYPES["Detached House"], "Standalone")
		self.assertEqual(BUILDING_TYPES["Block of Flats"], "Flats")
		self.assertEqual(UNIT_TYPES["Bungalow"], "Standalone")
		self.assertEqual(UNIT_TYPES["Terrace"], "Terrace unit")


class TestLevyRun(Base):
	def setUp(self):
		super().setUp()
		setup_billing(self.company)

	def test_owner_of_three_units_is_billed_three_times_on_one_customer(self):
		owner = make_customer(f"Big Owner {frappe.generate_hash(length=5)}")
		units = [make_unit(self.company, unit_type="Terrace unit", building_type="Terrace", owner_customer=owner.name) for _ in range(3)]
		for u in units:
			add_occupant(u, make_contact("T", unique_phone()), make_customer(f"Ten {frappe.generate_hash(length=5)}"), role="Primary Resident", is_primary=1)
		run = frappe.get_doc({"doctype": "Levy Run", "company": self.company, "levy": "New gatehouse", "item": "Monthly estate dues", "amount": 15000, "due_date": add_days(today(), 30), "billed_party": "Owner", "target": "Unit type", "unit_type": "Terrace unit"}).insert(ignore_permissions=True)
		out = levy.run_levy(run.name)
		invoices = frappe.get_all("Sales Invoice", filters={"customer": owner.name, "charge_kind": "Levy", "docstatus": 1}, fields=["unit", "grand_total"])
		self.assertEqual(sorted(i.unit for i in invoices), sorted(u.name for u in units))
		self.assertTrue(all(i.grand_total == 15000 for i in invoices))
		self.assertGreaterEqual(out["created"], 3)
		with self.assertRaises(frappe.ValidationError):
			levy.run_levy(run.name)  # already run

	def test_only_estate_manager_can_run(self):
		run = frappe.get_doc({"doctype": "Levy Run", "company": self.company, "levy": "X", "item": "Monthly estate dues", "amount": 1, "due_date": today(), "target": "All units"}).insert(ignore_permissions=True)
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			levy.run_levy(run.name)


class TestGuardsOnCharges(Base):
	def setUp(self):
		super().setUp()
		setup_billing(self.company)

	def test_related_staff_cannot_change_their_own_units_charge_settings(self):
		staff = frappe.get_doc({"doctype": "User", "email": f"o.{frappe.generate_hash(length=5)}@example.com", "first_name": "O", "send_welcome_email": 0, "roles": [{"role": "Estate Office"}]}).insert(ignore_permissions=True).name
		frappe.db.set_value("Contact", self.contact.name, "staff_user", staff)
		frappe.set_user(staff)
		unit = frappe.get_doc("Unit", self.unit.name)
		unit.append("charge_settings", {"fee": "Monthly estate dues", "waive": 1, "active": 1})
		with self.assertRaises(frappe.PermissionError):
			unit.save(ignore_permissions=True)


class TestAccessCodeAccounting(Base):
	def setUp(self):
		super().setUp()
		from estate_ops.billing.setup import setup_billing

		setup_billing(self.company)

	def account(self):
		return frappe.db.get_value("Item Default", {"parent": "Access Code Service", "company": self.company}, "income_account")

	def test_estate_income_by_default_and_liability_when_payable_to_flexsource(self):
		income = frappe.db.get_value("Company", self.company, "default_income_account")
		self.assertEqual(self.account(), income)
		settings = frappe.get_doc("Estate Settings", self.company)
		settings.access_code_income_treatment = "Payable to Flexsource"
		settings.save(ignore_permissions=True)
		liability = self.account()
		self.assertIn("Payable to Flexsource", liability)
		self.assertEqual(frappe.db.get_value("Account", liability, "root_type"), "Liability")
		self.assertEqual(frappe.db.get_value("Estate Settings", self.company, "access_code_liability_account"), liability)
		settings.reload()
		settings.access_code_income_treatment = "Estate income"
		settings.save(ignore_permissions=True)
		self.assertEqual(self.account(), income)
		# the other charges are untouched
		self.assertEqual(frappe.db.get_value("Item Default", {"parent": "LAWMA Fee", "company": self.company}, "income_account"), f"LAWMA Fees Payable - {frappe.db.get_value('Company', self.company, 'abbr')}")

	def test_vat_is_a_per_charge_setting_with_inclusive_or_exclusive_pricing(self):
		meta = frappe.get_meta("Item")
		self.assertEqual(meta.get_field("vat_applicable").fieldtype, "Check")
		self.assertEqual(meta.get_field("vat_pricing").options.split("\n"), ["Exclusive", "Inclusive"])
		frappe.db.set_value("Item", "Access Code Service", {"vat_applicable": 1, "vat_pricing": "Inclusive"})
		self.assertEqual(frappe.db.get_value("Item", "Access Code Service", ["vat_applicable", "vat_pricing"]), (1, "Inclusive"))


class TestInfraction(Base):
	def setUp(self):
		super().setUp()
		from estate_ops.billing import infraction

		self.infraction = infraction
		setup_billing(self.company)
		self.owner = make_customer(f"Landlord {frappe.generate_hash(length=5)}")
		frappe.db.set_value("Unit", self.unit.name, "owner_customer", self.owner.name)

	def propose(self, customer=None, amount=7500, **extra):
		doc = frappe.get_doc(
			{"doctype": "Infraction", "unit": self.unit.name, "responsible_customer": (customer or self.customer).name,
			"amount": amount, "details": "Unleashed dog roaming the estate", "incident_on": "2026-11-08 17:30:00", **extra}
		)
		doc.insert(ignore_permissions=True)
		return doc

	def user(self, role):
		return frappe.get_doc({"doctype": "User", "email": f"i.{frappe.generate_hash(length=6)}@example.com", "first_name": "I", "send_welcome_email": 0, "roles": [{"role": role}]}).insert(ignore_permissions=True).name

	def declare_as_manager(self, doc):
		frappe.set_user(self.user("Estate Administrator"))
		try:
			return self.infraction.declare(doc.name)
		finally:
			frappe.set_user("Administrator")

	def test_fine_item_comes_from_billing_setup(self):
		self.assertEqual(frappe.db.get_value("Item", "Fine", "item_group"), "Fines")
		self.assertTrue(frappe.db.exists("Item Default", {"parent": "Fine", "company": self.company}))
		frappe.db.delete("Item Default", {"parent": "Fine", "company": self.company})
		setup_billing(self.company)  # re-running repairs it
		self.assertTrue(frappe.db.exists("Item Default", {"parent": "Fine", "company": self.company}))

	def test_free_form_fields_and_optional_tag(self):
		doc = self.propose()
		self.assertEqual((doc.status, doc.responsible_as, doc.amount, doc.offence_type, doc.location), ("Proposed", "Occupant", 7500, None, None))
		self.assertEqual(self.propose(self.owner).responsible_as, "Owner")
		if not frappe.db.exists("Infraction Type", "Dog"):
			frappe.get_doc({"doctype": "Infraction Type", "offence_type": "Dog"}).insert(ignore_permissions=True)
		tagged = self.propose(offence_type="Dog", location="Gate 2")
		self.assertEqual((tagged.offence_type, tagged.location), ("Dog", "Gate 2"))

	def test_what_happened_and_a_positive_amount_are_required(self):
		for bad in ({"amount": 0}, {"amount": -5}, {"details": " "}):
			with self.assertRaises(frappe.ValidationError):
				self.propose(**bad)

	def test_responsible_party_must_belong_to_the_unit(self):
		with self.assertRaises(frappe.ValidationError):
			self.propose(make_customer(f"Stranger {frappe.generate_hash(length=5)}"))

	def test_office_can_edit_and_withdraw_before_declaring(self):
		doc = self.propose()
		doc.amount = 9000
		doc.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("Infraction", doc.name, "amount"), 9000)
		frappe.set_user(self.user("Estate Office"))
		self.infraction.withdraw(doc.name, "Wrong unit")
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Infraction", doc.name, ["status", "invoice", "withdrawal_reason"]), ("Withdrawn", None, "Wrong unit"))
		with self.assertRaises(frappe.ValidationError):
			self.infraction.declare(doc.name)

	def test_declaring_raises_a_fine_invoice_with_what_happened_as_the_line(self):
		doc = self.propose(self.owner)
		manager = self.user("Estate Administrator")
		frappe.set_user(manager)
		name = self.infraction.declare(doc.name)
		frappe.set_user("Administrator")
		si = frappe.get_doc("Sales Invoice", name)
		self.assertEqual((si.customer, si.charge_kind, si.docstatus, si.grand_total, si.unit), (self.owner.name, "Fine", 1, 7500, self.unit.name))
		self.assertEqual((si.items[0].item_code, si.items[0].description), ("Fine", "Unleashed dog roaming the estate"))
		self.assertEqual(si.infraction, doc.name)
		doc.reload()
		self.assertEqual((doc.status, doc.declared_by, doc.invoice), ("Declared", manager, name))
		with self.assertRaises(frappe.ValidationError):
			self.infraction.declare(doc.name)  # no second invoice
		with self.assertRaises(frappe.ValidationError):
			self.infraction.withdraw(doc.name)
		doc.amount = 1
		with self.assertRaises(frappe.ValidationError):
			doc.save(ignore_permissions=True)  # a declared fine cannot be edited

	def test_declaring_notifies_with_the_invoice_issued_template(self):
		doc = self.propose()
		with patch("estate_ops.whatsapp.notify._enqueue") as enqueue:
			name = self.declare_as_manager(doc)
		enqueue.assert_called_once_with("send_invoice_issued", invoice=name)

	def test_only_an_estate_manager_declares_or_reverses(self):
		doc = self.propose()
		frappe.set_user(self.user("Estate Office"))
		with self.assertRaises(frappe.PermissionError):
			self.infraction.declare(doc.name)
		frappe.set_user("Administrator")
		self.declare_as_manager(doc)
		frappe.set_user(self.user("Estate Office"))
		with self.assertRaises(frappe.PermissionError):
			self.infraction.reverse(doc.name, "no")
		frappe.set_user("Administrator")

	def test_reversal_needs_a_reason_and_issues_a_credit_note(self):
		doc = self.propose()
		self.declare_as_manager(doc)
		manager = self.user("Estate Administrator")
		frappe.set_user(manager)
		with self.assertRaises(frappe.ValidationError):
			self.infraction.reverse(doc.name, " ")
		note = self.infraction.reverse(doc.name, "Dog belonged to a visitor")
		frappe.set_user("Administrator")
		doc.reload()
		self.assertEqual((doc.status, doc.reversed_by, doc.reversal_reason, doc.credit_note), ("Reversed", manager, "Dog belonged to a visitor", note))
		cn = frappe.get_doc("Sales Invoice", note)
		self.assertEqual((cn.is_return, cn.docstatus, cn.return_against, cn.grand_total), (1, 1, doc.invoice, -7500))
		self.assertEqual(frappe.db.get_value("Sales Invoice", doc.invoice, "outstanding_amount"), 0)
		with self.assertRaises(frappe.ValidationError):
			self.infraction.reverse(doc.name, "again")  # only once

	def test_an_undeclared_fine_cannot_be_reversed(self):
		doc = self.propose()
		frappe.set_user(self.user("Estate Administrator"))
		with self.assertRaises(frappe.ValidationError):
			self.infraction.reverse(doc.name, "x")
		frappe.set_user("Administrator")

	def test_fines_count_towards_the_three_month_suspension(self):
		self.bill(2)
		self.bill(1)
		self.assertNotEqual(status_mod.get_customer_account_status(self.customer.name, self.unit.name)["status"], "Suspended")
		self.bill(0, kind="Fine")  # the third unpaid charge is a fine
		self.assertEqual(status_mod.get_customer_account_status(self.customer.name, self.unit.name)["status"], "Suspended")

	def test_self_dealing_guard_refuses_staff_acting_on_their_own_household(self):
		doc = self.propose()
		manager = self.user("Estate Administrator")
		frappe.db.set_value("Contact", self.contact.name, "staff_user", manager)
		frappe.set_user(manager)
		with self.assertRaises(frappe.PermissionError):
			self.infraction.declare(doc.name)
		with self.assertRaises(frappe.PermissionError):
			self.infraction.withdraw(doc.name, "mine")
		with self.assertRaises(frappe.PermissionError):
			doc.amount = 1
			doc.save(ignore_permissions=True)  # editing your own household's fine is refused too
		self.assertEqual(frappe.db.get_value("Infraction", doc.name, "status"), "Proposed")
		with self.assertRaises(frappe.PermissionError):
			self.propose()  # proposing against your own household is refused too

	def test_estate_manager_can_run_a_levy_too(self):
		run = frappe.get_doc({"doctype": "Levy Run", "company": self.company, "levy": "Gate", "item": "Monthly estate dues", "amount": 100, "due_date": add_days(today(), 30), "billed_party": "Occupant", "target": "All units"}).insert(ignore_permissions=True)
		frappe.set_user(self.user("Estate Administrator"))
		out = levy.run_levy(run.name)
		self.assertGreaterEqual(out["created"], 1)
		self.assertNotEqual(frappe.session.user, "Administrator")  # the elevation is undone


ESTATE_OPS_ROOT = __import__("os").path.dirname(__import__("os").path.dirname(__file__))
SETTINGS_MODULE = "estate_ops.estate_ops.doctype.estate_settings.estate_settings.lawma_enabled"


class TestLawmaSwitchAndZeroAccessCharge(Base):
	"""Estate Settings > LAWMA enabled, the zero-amount access-code charge, and the 'Monthly estate dues' name."""

	def setUp(self):
		super().setUp()
		setup_billing(self.company)

	def lawma_off(self):
		set_estate_setting(self, self.company, lawma_enabled=0)

	def kinds(self, unit=None):
		return sorted(frappe.get_all("Sales Invoice", filters={"unit": (unit or self.unit).name, "docstatus": 1}, pluck="charge_kind"))

	def zero_access_code(self):
		settings = frappe.get_doc("Estate Settings", self.company)
		for row in settings.default_charges:
			if row.item == "Access Code Service":
				row.amount = 0
		settings.save(ignore_permissions=True)

	# --- the switch ---------------------------------------------------------------
	def test_default_is_on_and_the_field_is_system_manager_only(self):
		from estate_ops.estate_ops.doctype.estate_settings.estate_settings import lawma_enabled

		self.assertTrue(lawma_enabled(self.company))
		field = frappe.get_meta("Estate Settings").get_field("lawma_enabled")
		self.assertEqual(field.permlevel, 1)  # permlevel 1 is granted to System Manager only
		self.assertEqual([p.role for p in frappe.get_meta("Estate Settings").permissions if p.permlevel == 1], ["System Manager"])

	def test_off_the_monthly_job_raises_no_lawma_invoice(self):
		self.lawma_off()
		monthly.generate_monthly_invoices(self.company)
		self.assertEqual(self.kinds(), ["Estate"])

	def test_on_it_still_raises_both(self):
		monthly.generate_monthly_invoices(self.company)
		self.assertEqual(self.kinds(), ["Estate", "LAWMA"])

	def test_off_the_daily_lawma_job_does_nothing_and_on_it_runs(self):
		with patch.object(lawma, "process_company") as run:
			self.lawma_off()
			lawma.run_daily(get_first_day(today()))
			self.assertNotIn(self.company, [c.args[0] for c in run.call_args_list])
			set_estate_setting(self, self.company, lawma_enabled=1)
			lawma.run_daily(get_first_day(today()))
			self.assertIn(self.company, [c.args[0] for c in run.call_args_list])

	def test_off_every_monthly_total_leaves_lawma_out(self):
		from estate_ops.billing import credit as credit_mod
		from estate_ops.payments import sessions

		self.zero_access_code()
		on_total = credit_mod.monthly_total(self.customer.name)
		self.assertEqual(on_total, 22000)  # dues 15,000 + LAWMA 7,000 (access code is zero)
		self.lawma_off()
		self.assertEqual(credit_mod.monthly_total(self.customer.name), 15000)
		self.assertEqual(sessions.unit_monthly(self.customer.name, self.unit.name), 15000)
		self.assertEqual([k for k, _a in credit_mod.monthly_lines(self.customer.name)], ["Estate"])
		choices = sessions.advance_choices(self.customer.name, self.unit.name, self.company)
		self.assertEqual([c["amount"] for c in choices[:3]], [15000, 30000, 45000])

	def test_off_covers_you_to_counts_months_of_dues_only(self):
		from estate_ops.billing import credit as credit_mod

		self.zero_access_code()
		self.lawma_off()
		with patch.object(credit_mod, "credit", return_value=45000):
			self.assertEqual(credit_mod.months_covered(self.customer.name), 3)  # on, with LAWMA: 2

	def test_off_no_pay_lawma_only_option_and_it_is_refused_server_side(self):
		from estate_ops.payments import sessions

		self.bill(1, kind="LAWMA", amount=7000)
		self.bill(1, kind="Estate", amount=15000)
		on = [o["purpose"] for o in sessions.pay_options(self.customer.name, self.unit.name)["options"]]
		self.assertIn("lawma", on)
		self.lawma_off()
		off = [o["purpose"] for o in sessions.pay_options(self.customer.name, self.unit.name)["options"]]
		self.assertNotIn("lawma", off)
		self.assertIn("everything", off)
		with self.assertRaises(frappe.ValidationError):
			sessions.amount_for(self.customer.name, self.unit.name, "lawma")

	def test_off_reminder_texts_never_mention_lawma(self):
		self.assertIn("LAWMA", reminders._excl(self.company))
		self.lawma_off()
		self.assertEqual(reminders._excl(self.company), "")

	def test_off_pre_due_reminder_total_excludes_lawma_invoices(self):
		next_first = add_months(get_first_day(today()), 1)
		self.bill(-1, kind="Estate", amount=15000)  # falls due on the 1st of next month
		self.bill(-1, kind="LAWMA", amount=7000)
		self.lawma_off()
		amounts = []

		def fake_send(key, co, contact, params, **kw):
			amounts.append(params[0])
			return {"whatsapp": "sent", "email": "none"}

		with patch.object(notify, "send", side_effect=fake_send), patch.object(reminders, "pre_due_window", return_value=True):
			reminders.send_pre_due_reminders(self.company, add_days(next_first, -2))
		self.assertEqual(amounts, [notify.money(15000)])

	def test_off_cards_and_report_say_lawma_is_switched_off(self):
		from estate_ops.estate_ops.report.lawma_defaulters import lawma_defaulters
		from estate_ops.utils import workspace_cards

		with patch(SETTINGS_MODULE, return_value=False):
			self.assertEqual(workspace_cards.outstanding_lawma()["value"], "LAWMA is switched off")
			self.assertEqual(workspace_cards.lawma_owed_to_lawma()["value"], "LAWMA is switched off")
			columns, data, message = lawma_defaulters.execute({})
			self.assertEqual(data, [])
			self.assertIn("LAWMA is switched off", message)
		with patch(SETTINGS_MODULE, return_value=True):
			self.assertEqual(workspace_cards.outstanding_lawma()["fieldtype"], "Currency")
			self.assertEqual(len(lawma_defaulters.execute({})), 2)

	def test_off_the_portal_offers_no_lawma_issue_category(self):
		from estate_ops.portal import issues

		self.assertIn("Waste/LAWMA", issues.offered_categories(self.customer.name))
		self.lawma_off()
		self.assertNotIn("Waste/LAWMA", issues.offered_categories(self.customer.name))

	def test_turning_it_back_on_bills_from_the_next_run_and_back_bills_nothing(self):
		last_month = add_months(get_first_day(today()), -1)
		# resident since before last month: the arrival month is not billed
		frappe.db.set_value("Unit Occupant", {"parent": self.unit.name}, "active_from", add_months(last_month, -2))
		self.lawma_off()
		monthly.generate_monthly_invoices(self.company, month=last_month)
		self.assertEqual(self.kinds(), ["Estate"])
		set_estate_setting(self, self.company, lawma_enabled=1)
		monthly.generate_monthly_invoices(self.company)  # this month's run
		self.assertEqual(self.kinds(), ["Estate", "Estate", "LAWMA"])
		lawma_months = frappe.get_all("Sales Invoice", filters={"unit": self.unit.name, "charge_kind": "LAWMA", "docstatus": 1}, pluck="billing_month")
		self.assertEqual([getdate(m) for m in lawma_months], [get_first_day(today())])  # only this month, nothing back-billed

	# --- the access-code charge at zero -------------------------------------------------
	def test_zero_access_code_puts_no_line_on_the_invoice_and_no_vat_change(self):
		self.zero_access_code()
		self.lawma_off()
		monthly.generate_monthly_invoices(self.company)
		invoice = frappe.get_doc("Sales Invoice", frappe.get_all("Sales Invoice", filters={"unit": self.unit.name, "docstatus": 1}, pluck="name")[0])
		self.assertEqual([i.item_code for i in invoice.items], ["Monthly estate dues"])
		self.assertEqual(invoice.grand_total, 15000)
		self.assertEqual(invoice.total_taxes_and_charges or 0, 0)

	def test_the_access_code_price_can_be_raised_again_with_no_code_change(self):
		self.zero_access_code()
		settings = frappe.get_doc("Estate Settings", self.company)
		for row in settings.default_charges:
			if row.item == "Access Code Service":
				row.amount = 500
		settings.save(ignore_permissions=True)
		lines = monthly.fee_lines(frappe.get_doc("Unit", self.unit.name), frappe.get_doc("Estate Settings", self.company))
		self.assertIn(("Access Code Service", 500), [(l["item"], l["amount"]) for l in lines])

	def test_each_units_monthly_bill_is_the_dues_only(self):
		from estate_ops.billing import credit as credit_mod

		self.zero_access_code()
		self.lawma_off()
		flat = make_unit(self.company, unit_type="Flat", building_type="Flats")
		other = make_customer(f"Flat {frappe.generate_hash(length=5)}")
		add_occupant(flat, make_contact("Flatty", unique_phone()), other, role="Primary Resident", is_primary=1)
		self.assertEqual(credit_mod.monthly_total(self.customer.name), 15000)  # Standalone
		self.assertEqual(credit_mod.monthly_total(other.name), 10000)  # Flat

	# --- the name ---------------------------------------------------------------------
	def test_the_dues_item_is_called_monthly_estate_dues_with_its_description(self):
		from estate_ops.billing.setup import DUES_DESCRIPTION, DUES_ITEM

		self.assertEqual(DUES_ITEM, "Monthly estate dues")
		self.assertFalse(frappe.db.exists("Item", "Estate Dues"))
		self.assertEqual(frappe.db.get_value("Item", DUES_ITEM, ["item_name", "description"]), (DUES_ITEM, DUES_DESCRIPTION))
		monthly.generate_monthly_invoices(self.company)
		line = frappe.get_all("Sales Invoice Item", filters={"parent": ["in", frappe.get_all("Sales Invoice", filters={"unit": self.unit.name}, pluck="name")], "item_code": DUES_ITEM}, fields=["description"])[0]
		self.assertTrue(line.description.startswith("Monthly estate dues for "))

	def test_renaming_the_old_item_moves_every_link(self):
		from estate_ops.billing.setup import DUES_ITEM, OLD_DUES_ITEM, rename_dues_item

		frappe.rename_doc("Item", DUES_ITEM, OLD_DUES_ITEM, force=True)  # pretend this is production before the release
		self.assertTrue(rename_dues_item())
		self.assertTrue(frappe.db.exists("Item", DUES_ITEM))
		self.assertFalse(frappe.db.exists("Item", OLD_DUES_ITEM))
		items = frappe.get_all("Estate Default Charge", filters={"parent": self.company}, pluck="item")
		self.assertIn(DUES_ITEM, items)
		self.assertNotIn(OLD_DUES_ITEM, items)

	def test_no_old_wording_left_in_the_app(self):
		import os
		import re

		bad = re.compile(r"Estate Dues|[Ss]ecurity dues|[Ss]ecurity service|Estate dues")
		hits = []
		skip = ("test_", "rename_dues_item.py", "setup.py", "billing.md", "whatsapp-templates.md")  # the rename and the two docs that describe it name the old item
		repo = os.path.dirname(ESTATE_OPS_ROOT)
		for base in (ESTATE_OPS_ROOT, os.path.join(repo, "docs")):
			for root, _d, files in os.walk(base):
				if "__pycache__" in root or "node_modules" in root:
					continue
				for f in files:
					if f.endswith((".py", ".json", ".html", ".js", ".md", ".txt")) and not f.startswith(skip) and f not in skip:
						text = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()
						if bad.search(text):
							hits.append(os.path.join(root, f))
		self.assertEqual(hits, [])

	# --- an owner with no number (Sam) --------------------------------------------------
	def test_a_contact_with_no_phone_or_email_is_skipped_not_failed(self):
		sam = frappe.get_doc({"doctype": "Contact", "first_name": "Sam", "estate_details_incomplete": 1}).insert(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("Contact", sam.name, "estate_details_incomplete"), 1)
		with patch("estate_ops.whatsapp.notify.frappe.sendmail") as mail:
			result = notify.send("pre_due_reminder", self.company, sam.name, ["₦1", "May", "1 Jun"], dual=True, reference=("Customer", "sam-test"))
		self.assertNotIn("sent", result.values())
		self.assertNotIn("failed", result.values())
		mail.assert_not_called()

	# --- a staff member who is also a resident: two separate logins ---------------------------
	def test_resident_login_uses_the_residents_own_email_and_never_touches_the_staff_user(self):
		from estate_ops.portal import self_dealing, website_users

		tag = frappe.generate_hash(length=6).lower()
		staff_email, resident_email = f"sec.{tag}@example.com", f"resident.{tag}@example.org"
		staff = frappe.get_doc({"doctype": "User", "email": staff_email, "first_name": "Sec", "send_welcome_email": 0, "user_type": "System User",
			"roles": [{"role": "Estate Administrator"}]}).insert(ignore_permissions=True)
		before = (staff.user_type, sorted(r.role for r in staff.roles), staff.enabled)
		resident = frappe.get_doc({"doctype": "Contact", "first_name": "Sec", "last_name": tag, "email_ids": [{"email_id": resident_email, "is_primary": 1}],
			"phone_nos": [{"phone": unique_phone(), "is_primary_mobile_no": 1}], "staff_user": staff_email}).insert(ignore_permissions=True)
		customer = make_customer(f"Sec household {tag}")
		unit = make_unit(self.company, unit_type="Standalone", building_type="Standalone")
		add_occupant(unit, resident, customer, role="Primary Resident", is_primary=1, whatsapp_verified=1)
		login = website_users.ensure_website_user(resident.name, customer.name)
		self.assertEqual(login, resident_email)
		self.assertEqual(frappe.db.get_value("User", login, "user_type"), "Website User")
		self.assertEqual(frappe.db.get_value("Contact", resident.name, "user"), resident_email)
		after = frappe.get_doc("User", staff_email)
		self.assertEqual((after.user_type, sorted(r.role for r in after.roles), after.enabled), before)  # the staff User is untouched
		self.assertIn(staff_email, self_dealing.related_staff(customer.name))  # and she is "related": the guards refuse her on this household
