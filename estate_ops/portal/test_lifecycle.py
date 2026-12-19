"""Move-in / move-out addendum, first release: the Resident lifecycle switches (§9), two-step move-out with the exit
form and gate check (§3), arrival grace (§4) and the community access hold (§1)."""

import secrets
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_months, get_first_day, getdate, today

from estate_ops.access import gate, hold, household, service
from estate_ops.billing import arrival, monthly
from estate_ops.billing.setup import setup_billing
from estate_ops.portal import archive, moveout
from estate_ops.utils import lifecycle
from estate_ops.utils.estate_test_fixtures import (
	add_occupant, make_company, make_contact, make_customer, make_unit, pay_invoice, set_estate_setting, unique_phone,
)

COMPANY = "Lifecycle Test Co"
ACCESS_ITEM = "Test Community Access Code"
COMMIT = patch.object(frappe.db, "commit")


def make_access_item(company):
	if not frappe.db.exists("Item", ACCESS_ITEM):
		item = frappe.get_doc({"doctype": "Item", "item_code": ACCESS_ITEM, "item_name": ACCESS_ITEM, "item_group": "Recurring Dues",
			"stock_uom": "Nos", "is_stock_item": 0, "estate_access_code_charge": 1})
		item.append("item_defaults", {"company": company, "income_account": frappe.db.get_value("Company", company, "default_income_account")})
		item.insert(ignore_permissions=True)
	return ACCESS_ITEM


class LifecycleBase(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_company(COMPANY)
		setup_billing(COMPANY)
		make_access_item(COMPANY)
		frappe.db.commit()

	def setUp(self):
		COMMIT.start()
		self.addCleanup(COMMIT.stop)
		self.company = COMPANY
		self.settings(billing_enabled=1, notifications_enabled=0, **lifecycle.SWITCHES)
		self.unit, self.customer, self.primary = self.household()
		self.member = make_contact("Member", unique_phone())
		add_occupant(self.unit, self.member, self.customer, role="Household", can_generate_codes=1,
			active_from=add_days(today(), -400))
		self.driver = make_contact("Driver", unique_phone())
		add_occupant(self.unit, self.driver, self.customer, role="Staff", active_from=add_days(today(), -400))
		self.unit.reload()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def settings(self, **values):
		set_estate_setting(self, self.company, **values)

	def household(self, since=-400, unit_type="Standalone", **unit_extra):
		unit = make_unit(self.company, unit_type=unit_type, building_type="Standalone" if unit_type == "Standalone" else "Flats", **unit_extra)
		customer = make_customer(f"Home {secrets.token_hex(4)}")
		contact = make_contact("Resident", unique_phone())
		add_occupant(unit, contact, customer, role="Primary Resident", active_from=add_days(today(), since), can_generate_codes=1)
		unit.reload()
		return unit, customer, contact

	def row(self, contact, unit=None):
		doc = frappe.get_doc("Unit", (unit or self.unit).name)
		return next(r for r in doc.occupants if r.contact == contact.name)

	def staff(self, *roles, user_type="System User"):
		email = f"life-{secrets.token_hex(5)}@role-test.example"
		user = frappe.get_doc({"doctype": "User", "email": email, "first_name": "Staff", "send_welcome_email": 0,
			"user_type": user_type, "roles": [{"role": r} for r in roles]})
		user.flags.ignore_validate = True
		user.insert(ignore_permissions=True)
		frappe.db.set_value("User", email, "user_type", user_type)
		return email

	def code(self, contact=None, customer=None):
		return household.make_standard_code((contact or self.primary).name, (customer or self.customer).name, "Visitor")


# -- switches ----------------------------------------------------------------------------------


class TestSwitches(LifecycleBase):
	def doc(self):
		return frappe.get_doc("Estate Settings", self.company)

	def save(self, reason="Testing", **values):
		doc = self.doc()
		doc.update(values)
		doc.lifecycle_change_reason = reason
		doc.flags.ignore_permissions = True
		doc.save(ignore_version=False)  # Frappe skips the version log under test unless asked
		return doc

	def test_starting_values(self):
		on = {k for k, v in lifecycle.SWITCHES.items() if v}
		self.assertEqual(set(lifecycle.SWITCHES) - on, {"enable_landlord_clearance", "enable_clearance_override",
			"enable_tenant_debt_transfer", "enable_credit_refund", "enable_short_let", "enable_landlord_portal", "enable_ownership_change"})
		for switch, value in lifecycle.SWITCHES.items():
			self.assertEqual(lifecycle.is_enabled("No Such Estate", switch), bool(value), switch)

	def test_a_change_needs_a_reason_which_is_logged_then_cleared(self):
		with self.assertRaisesRegex(frappe.ValidationError, "reason for change"):
			self.save(reason="", enable_arrival_grace=0)
		self.save(reason="Committee decision", enable_arrival_grace=0)
		self.assertFalse(lifecycle.is_enabled(self.company, "enable_arrival_grace"))
		self.assertFalse(frappe.db.get_value("Estate Settings", self.company, "lifecycle_change_reason"))
		version = frappe.get_all("Version", filters={"ref_doctype": "Estate Settings", "docname": self.company}, pluck="data", order_by="creation desc", limit=1)
		self.assertIn("Committee decision", version[0])
		log = frappe.get_all("Staff Action Log", filters={"reference_name": self.company, "outcome": "Settings change"}, pluck="detail", order_by="creation desc", limit=1)
		self.assertIn("Committee decision", log[0])

	def test_later_phase_switches_start_off_and_can_be_turned_on(self):
		self.assertEqual(lifecycle.NOT_BUILT, ())
		for switch in ("enable_landlord_portal", "enable_short_let", "enable_credit_refund", "enable_tenant_debt_transfer"):
			self.assertEqual(lifecycle.SWITCHES[switch], 0)
			self.save(**{switch: 1})
			self.assertTrue(lifecycle.is_enabled(self.company, switch))

	def test_dependencies(self):
		for values in (
			{"enable_exit_form": 0},  # the email and gate switches still need it
			{"enable_access_hold": 0},  # stop billing on hold still needs it
			{"enable_landlord_clearance": 1},
			{"enable_ownership_change": 1},
		):
			with self.assertRaisesRegex(frappe.ValidationError, "needs", msg=str(values)):
				self.save(**values)
		self.save(enable_exit_form=0, exit_form_email_all_staff=0, enable_gate_exit_check=0)

	def test_excluded_roles_cannot_be_listed(self):
		for role in ("Auditor", "Security Gate", "Payment Gateway Service"):
			doc = self.doc()
			doc.append("exit_form_email_roles", {"role": role})
			doc.lifecycle_change_reason = "x"
			doc.flags.ignore_permissions = True
			with self.assertRaisesRegex(frappe.ValidationError, "never sent", msg=role):
				doc.save()

	def test_two_step_cannot_be_switched_off_with_a_request_open(self):
		name = moveout.initiate(self.unit.name, self.row(self.primary).name, add_days(today(), 5))["name"]
		with self.assertRaisesRegex(frappe.ValidationError, name):
			self.save(enable_two_step_moveout=0)
		moveout.cancel(name, "Not going")
		self.save(enable_two_step_moveout=0)

	def test_access_hold_cannot_be_switched_off_while_a_unit_is_held(self):
		hold.place(self.unit.name, "Community request", "Management")
		with self.assertRaisesRegex(frappe.ValidationError, self.unit.name):
			self.save(enable_access_hold=0, stop_access_billing_on_hold=0)
		self.settings(billing_enabled=0)
		hold.lift(self.unit.name, "Settled")
		self.save(enable_access_hold=0, stop_access_billing_on_hold=0)
		with self.assertRaisesRegex(frappe.ValidationError, "switched off in Estate Settings"):
			hold.place(self.unit.name, "Other", "Someone")
		self.assertFalse(moveout.unit_state(self.unit.name)["access_hold"])

	def test_two_step_off_restores_the_single_step_and_refuses_initiate(self):
		with self.assertRaisesRegex(frappe.ValidationError, "two steps"):
			archive.archive_occupant(self.unit.name, self.row(self.primary).name)
		self.settings(enable_two_step_moveout=0)
		with self.assertRaisesRegex(frappe.ValidationError, "switched off in Estate Settings"):
			moveout.initiate(self.unit.name, self.row(self.primary).name, today())
		with patch("frappe.sendmail"):
			self.assertTrue(archive.archive_occupant(self.unit.name, self.row(self.primary).name)["ok"])
		self.assertEqual(frappe.db.get_value("Contact", self.primary.name, "estate_resident_status"), "Former Resident")


# -- two-step move-out ---------------------------------------------------------------------------


class TestMoveOut(LifecycleBase):
	def start(self, contact=None, days=0):
		return moveout.initiate(self.unit.name, self.row(contact or self.primary).name, add_days(today(), days))["name"]

	def request(self, name):
		return frappe.get_doc("Move Out Request", name)

	def complete(self, name):
		with patch("frappe.sendmail") as mail:
			out = moveout.complete(name)
		return out, mail

	def test_household_goes_straight_to_cleared_and_completes(self):
		code, _error = self.code()
		name = self.start()
		self.assertRegex(name, r"^EXIT-\d{4}-\d{5}$")
		self.assertEqual(self.request(name).status, "Cleared")
		self.assertEqual(self.request(name).clearance_line, "Not required (landlord clearance switched off)")
		out, _mail = self.complete(name)
		self.assertTrue(out["applied"])
		doc = self.request(name)
		self.assertEqual(doc.status, "Completed")
		self.assertTrue(doc.exit_form)
		self.assertEqual(frappe.db.get_value("Unit", self.unit.name, "status"), "Vacant")
		self.assertEqual(frappe.db.get_value("Access Code", code.name, "status"), "Cancelled")
		for contact in (self.primary, self.member, self.driver):
			self.assertEqual(frappe.db.get_value("Contact", contact.name, "estate_resident_status"), "Former Resident")
		self.assertEqual(getdate(frappe.db.get_value("Contact", self.primary.name, "estate_move_out_date")), getdate(today()))

	def test_complete_is_refused_until_cleared(self):
		name = self.start()
		frappe.db.set_value("Move Out Request", name, "status", "Awaiting landlord clearance")
		with self.assertRaisesRegex(frappe.ValidationError, "cleared"):
			moveout.complete(name)

	def test_future_date_takes_effect_on_the_day(self):
		name = self.start(days=3)
		out, _mail = self.complete(name)
		self.assertFalse(out["applied"])
		self.assertEqual(frappe.db.get_value("Unit", self.unit.name, "status"), "Occupied")
		moveout.apply_due()
		self.assertFalse(self.request(name).applied_on)
		frappe.db.set_value("Move Out Request", name, "expected_date", today())
		moveout.apply_due()
		self.assertTrue(self.request(name).applied_on)
		self.assertEqual(frappe.db.get_value("Unit", self.unit.name, "status"), "Vacant")

	def test_single_member(self):
		name = self.start(self.driver)
		self.assertEqual(self.request(name).clearance_line, "Not required (single member)")
		self.complete(name)
		doc = self.request(name)
		self.assertEqual([p.contact for p in doc.people], [self.driver.name])
		self.assertEqual(doc.balance_line, "Not applicable (single member)")
		self.assertNotIn("Dependants", moveout.exit_form_html(doc))
		self.assertEqual(frappe.db.get_value("Unit", self.unit.name, "status"), "Occupied")
		self.assertFalse(frappe.db.get_value("Customer", self.customer.name, "moved_out"))

	def test_block_without_clearance_and_unpaid_invoice(self):
		block = frappe.get_doc({"doctype": "Block", "block_name": f"Exempt {secrets.token_hex(3)}", "company": self.company,
			"requires_landlord_clearance": 0}).insert(ignore_permissions=True)
		frappe.db.set_value("Building", self.unit.building, "block", block.name)
		monthly.make_invoice(self.company, self.unit, self.customer.name, "Estate", [{"item": ACCESS_ITEM, "amount": 400}],
			get_first_day(today()), add_months(get_first_day(today()), 1))
		self.settings(enable_landlord_clearance=1)  # on or off, an exempt block needs no landlord and no owner
		name = self.start()
		self.assertEqual(self.request(name).clearance_line, f"Not required ({block.name})")
		self.complete(name)
		self.assertIn("Owed: ₦400", self.request(name).balance_line)
		self.assertEqual(frappe.db.get_value("Customer", self.customer.name, ["estate_former_resident_debt", "disabled"]), (1, 0))

	def test_resident_in_credit_is_not_disabled(self):
		name = self.start()
		with patch("estate_ops.portal.archive.credit", return_value=500):
			self.complete(name)
		self.assertEqual(frappe.db.get_value("Customer", self.customer.name, "disabled"), 0)

	def test_a_person_in_another_unit_only_leaves_this_one(self):
		other = make_unit(self.company, unit_type="Standalone", building_type="Standalone")
		add_occupant(other, self.primary, self.customer, role="Primary Resident", active_from=add_days(today(), -100))
		self.complete(self.start())
		self.assertEqual(frappe.db.get_value("Unit", self.unit.name, "status"), "Vacant")
		self.assertEqual(frappe.db.get_value("Unit", other.name, "status"), "Occupied")
		self.assertNotEqual(frappe.db.get_value("Contact", self.primary.name, "estate_resident_status"), "Former Resident")
		self.assertFalse(frappe.db.get_value("Customer", self.customer.name, "moved_out"))

	def test_one_open_request_and_cancel(self):
		name = self.start(days=2)
		with self.assertRaisesRegex(frappe.ValidationError, name):
			self.start(self.driver)
		with self.assertRaisesRegex(frappe.ValidationError, "reason"):
			moveout.cancel(name, "")
		self.complete(name)
		moveout.cancel(name, "Staying after all")  # completed ahead of the date: still cancellable
		moveout.apply_due()
		self.assertEqual(frappe.db.get_value("Unit", self.unit.name, "status"), "Occupied")

	def test_only_the_office_and_the_administrator(self):
		"""Spec 10: move-in/out is the Estate Office's and the Estate Administrator's; nobody else's."""
		name = self.start()
		frappe.set_user(self.staff("Finance Office"))
		for call in (lambda: self.start(self.driver), lambda: moveout.complete(name), lambda: moveout.cancel(name, "x")):
			with self.assertRaises(frappe.PermissionError):
				call()

	def test_exit_form_content_and_recipients(self):
		settings = frappe.get_doc("Estate Settings", self.unit.company)  # the defaults, whatever an earlier run left
		settings.set(lifecycle.ROLE_TABLE, [{"role": r} for r in lifecycle.DEFAULT_EXIT_ROLES])
		settings.lifecycle_change_reason = "test: the default recipients"
		settings.flags.ignore_permissions = True
		settings.save()
		wanted = [self.staff(role) for role in lifecycle.DEFAULT_EXIT_ROLES]
		auditor = self.staff("Auditor")
		both = self.staff("Estate Administrator", "Auditor")
		service_user = self.staff("Payment Gateway Service")
		guard = self.staff("Security Gate", user_type="Website User")
		name = self.start()
		_out, mail = self.complete(name)
		sent = {c.kwargs["recipients"][0] for c in mail.call_args_list if c.kwargs.get("subject", "").startswith("Move-out authorised")}
		self.assertTrue(set(wanted) <= sent, set(wanted) - sent)
		self.assertFalse(sent & {auditor, both, service_user, guard, "Administrator"})
		html = moveout.exit_form_html(self.request(name))
		for text in (name, "Dependants", self.member.first_name, self.driver.first_name, "1 year, 1 month", "Nothing owed", "data:image/svg+xml"):
			self.assertIn(text, html)

	def test_all_staff_off_emails_manager_and_president_only(self):
		accountant, manager = self.staff("Finance Office"), self.staff("Estate Administrator")
		self.settings(exit_form_email_all_staff=0)
		recipients = moveout.exit_form_recipients(self.company)
		self.assertIn(manager, recipients)
		self.assertNotIn(accountant, recipients)

	def test_exit_form_off(self):
		self.settings(enable_exit_form=0)
		name = self.start()
		out, mail = self.complete(name)
		self.assertIsNone(out["exit_form"])
		self.assertFalse([c for c in mail.call_args_list if "Move-out" in c.kwargs.get("subject", "")])
		with self.assertRaisesRegex(frappe.ValidationError, "switched off"):
			moveout.generate_exit_form(name)

	def test_gate_check(self):
		name = self.start()
		frappe.set_user("Administrator")
		self.assertEqual(gate.exit_check(name)["result"], "Not found")  # not completed yet
		self.complete(name)
		result = gate.exit_check(name.lower())
		self.assertEqual(result["result"], "Valid")
		self.assertEqual(set(result), {"found", "valid", "result", "reference", "name", "unit", "date", "departed"})
		self.assertEqual(gate.exit_check("EXIT-2026-99999")["result"], "Not found")
		for days, expected in ((3, "Valid"), (4, "Not valid today"), (-7, "Valid"), (-8, "Not valid today")):
			frappe.db.set_value("Move Out Request", name, "expected_date", add_days(today(), days))
			self.assertEqual(gate.exit_check(name)["result"], expected, days)
		frappe.db.set_value("Move Out Request", name, "status", "Cancelled")
		self.assertEqual(gate.exit_check(name)["result"], "Cancelled")
		self.settings(enable_gate_exit_check=0)
		with self.assertRaisesRegex(frappe.ValidationError, "switched off"):
			gate.exit_check(name)


	def test_purge_covers_move_out_records(self):
		from estate_ops.retention import archive as retention

		name = self.start()
		self.complete(name)
		retention._anonymise_move_outs(retention.scope(self.member.name)["move_out_requests"], self.member.name, "Former Resident #1")
		doc = self.request(name)
		row = next(p for p in doc.people if p.contact == self.member.name)
		self.assertEqual((row.person_name, row.phone, doc.exit_form), ("Former Resident #1", None, None))
		self.assertFalse(frappe.get_all("File", filters={"attached_to_name": name}))


# -- arrival grace -------------------------------------------------------------------------------


class TestArrivalGrace(LifecycleBase):
	def bill(self, month=None):
		return monthly.generate_monthly_invoices(self.company, month)

	def count(self, unit):
		return frappe.db.count("Sales Invoice", {"unit": unit.name, "docstatus": 1})

	def test_arrival_month_is_free_and_the_next_is_billed_once(self):
		unit, customer, _contact = self.household(since=0)
		out = self.bill()
		self.assertEqual(self.count(unit), 0)
		self.assertTrue([e for e in out["exceptions"] if unit.name in e or "Arrival grace" in e])
		self.assertTrue(moveout.unit_state(unit.name)["arrival_grace"])
		next_month = add_months(get_first_day(today()), 1)
		self.bill(next_month)
		self.bill(next_month)
		self.assertEqual(self.count(unit), 2)  # dues + access on one, LAWMA on its own

	def test_switched_off_bills_the_arrival_month(self):
		self.settings(enable_arrival_grace=0)
		unit, _customer, _contact = self.household(since=0)
		self.bill()
		self.assertEqual(self.count(unit), 2)

	def test_moving_unit_is_not_an_arrival(self):
		other = make_unit(self.company, unit_type="Standalone", building_type="Standalone")
		add_occupant(other, make_contact("Mover", unique_phone()), self.customer, role="Primary Resident", active_from=today())
		self.assertFalse(arrival.is_arrival_month(self.company, self.customer.name, today()))


# -- access hold ---------------------------------------------------------------------------------


class TestAccessHold(LifecycleBase):
	def setUp(self):
		super().setUp()
		# a community unit: pays only a ₦400 access-code charge
		self.unit.reload()
		settings = frappe.get_doc("Estate Settings", self.company)
		for item in {r.item for r in settings.default_charges}:
			self.unit.append("charge_settings", {"fee": item, "waive": 1, "active": 1, "reason": "community"})
		settings.append("default_charges", {"item": ACCESS_ITEM, "charge_kind": "Estate", "unit_type": "Standalone", "amount": 400, "billed_party": "Occupant"})
		settings.flags.ignore_permissions = True
		settings.save()
		self.unit.save(ignore_permissions=True)
		self.unit.reload()
		self.month = get_first_day(today())

	def invoices(self):
		return frappe.get_all("Sales Invoice", filters={"unit": self.unit.name, "docstatus": 1},
			fields=["name", "grand_total", "outstanding_amount", "posting_date", "billing_month", "estate_access_hold"], order_by="creation")

	def place(self, on=None):
		name = hold.place(self.unit.name, "Community request", "the building management")["name"]
		if on:
			frappe.db.set_value("Access Hold", name, "placed_on", on)
		return name

	def status(self, name):
		return frappe.db.get_value("Access Hold", name, "status")

	def test_place_cancels_codes_and_refuses(self):
		code, _error = self.code()
		self.place()
		self.assertEqual(frappe.db.get_value("Access Code", code.name, ["status", "cancel_reason"]), ("Cancelled", "Access hold"))
		message = "Your access-code service is on hold at the request of the building management. Please contact them to restore it."
		self.assertEqual(household.request_standard_code(self.primary.name, self.customer.name, "John"), message)
		self.assertEqual(self.code()[1], message)
		self.assertEqual(service.refusal_for_creating(service.get_occupancy(self.member.name, self.customer.name)), message)
		with self.assertRaisesRegex(frappe.ValidationError, "access hold"):
			service.create_code(self.unit.name, "Desk visitor", "Standard", 60, 1, issued_by="Administrator")
		with self.assertRaisesRegex(frappe.ValidationError, "already"):
			self.place()

	def test_gate_refuses_a_code_that_slipped_through(self):
		code, _error = self.code()
		self.place()
		frappe.db.set_value("Access Code", code.name, "status", "Active")
		self.assertFalse(gate.lookup(code.code)["valid"])

	def test_not_billed_while_on_hold_on_the_first(self):
		name = self.place(on=add_days(self.month, -5))
		out = monthly.generate_monthly_invoices(self.company)
		self.assertEqual(self.invoices(), [])
		self.assertTrue([e for e in out["exceptions"] if "On access hold" in e])
		self.assertIn(self.month.strftime("%b %Y"), frappe.db.get_value("Access Hold", name, "months_not_billed"))

	def test_switch_off_keeps_billing_during_a_hold(self):
		self.settings(stop_access_billing_on_hold=0)
		self.place(on=add_days(self.month, -5))
		monthly.generate_monthly_invoices(self.company)
		self.assertEqual([i.grand_total for i in self.invoices()], [400])

	def test_lift_raises_the_full_month_and_restores_on_payment(self):
		code, _error = self.code()
		name = self.place(on=add_days(self.month, -5))
		monthly.generate_monthly_invoices(self.company)
		out = hold.lift(self.unit.name, "Settled")
		self.assertEqual(out["status"], "Lifted – awaiting payment")
		(invoice,) = self.invoices()
		self.assertEqual((invoice.grand_total, getdate(invoice.posting_date), getdate(invoice.billing_month), invoice.estate_access_hold),
			(400, getdate(today()), getdate(self.month), name))
		message = "Your access-code service will be restored once this month's ₦400 access-code invoice is paid. Send PAY to pay now."
		self.assertEqual(household.request_standard_code(self.primary.name, self.customer.name, "John"), message)
		self.assertEqual(household.make_standard_code(self.primary.name, self.customer.name, "John")[1], message)
		pay_invoice(frappe.get_doc("Sales Invoice", invoice.name), 100)
		self.assertEqual(self.status(name), "Lifted – awaiting payment")  # part paid
		pay_invoice(frappe.get_doc("Sales Invoice", invoice.name), 300)
		self.assertEqual(self.status(name), "Closed")  # the Payment Entry hook restored it
		self.assertTrue(self.code()[0])
		self.assertEqual(frappe.db.get_value("Access Code", code.name, "status"), "Cancelled")  # not revived
		# the lift month is billed once; the next 1st is billed normally
		monthly.generate_monthly_invoices(self.company)
		self.assertEqual(len(self.invoices()), 1)
		monthly.generate_monthly_invoices(self.company, add_months(self.month, 1))
		self.assertEqual(len(self.invoices()), 2)

	def test_lift_with_an_existing_invoice_raises_no_second_one(self):
		monthly.generate_monthly_invoices(self.company)
		name = self.place()  # after the month's invoice: it stands
		self.assertEqual(hold.lift(self.unit.name, "Settled")["status"], "Lifted – awaiting payment")
		self.assertEqual(len(self.invoices()), 1)
		self.assertEqual(frappe.db.get_value("Access Hold", name, "lift_invoice"), self.invoices()[0].name)

	def test_lift_when_already_paid_restores_at_once(self):
		monthly.generate_monthly_invoices(self.company)
		pay_invoice(frappe.get_doc("Sales Invoice", self.invoices()[0].name), 400)
		name = self.place()
		self.assertEqual(hold.lift(self.unit.name, "Settled")["status"], "Closed")
		self.assertEqual((self.status(name), len(self.invoices())), ("Closed", 1))

	def test_no_charge_restores_at_once(self):
		unit, customer, contact = self.household()
		for item in {r.item for r in frappe.get_doc("Estate Settings", self.company).default_charges}:
			unit.append("charge_settings", {"fee": item, "waive": 1, "active": 1, "reason": "x"})
		unit.save(ignore_permissions=True)
		hold.place(unit.name, "Estate request", "Office")
		self.assertEqual(hold.lift(unit.name, "Done")["status"], "Closed")
		self.assertTrue(self.code(contact, customer)[0])

	def test_the_five_minute_job_restores_what_a_hook_missed(self):
		name = self.place()
		hold.lift(self.unit.name, "Settled")
		frappe.db.set_value("Sales Invoice", self.invoices()[0].name, "outstanding_amount", 0)
		hold.restore_paid()
		self.assertEqual(self.status(name), "Closed")

	def test_move_out_closes_the_hold(self):
		name = self.place()
		request = moveout.initiate(self.unit.name, self.row(self.primary).name, today())["name"]
		with patch("frappe.sendmail"):
			moveout.complete(request)
		self.assertEqual(self.status(name), "Closed")

	def test_household_is_told_primary_and_deputy_only(self):
		with patch("estate_ops.whatsapp.notify._enqueue") as queued:
			self.place()
		self.assertEqual([c.kwargs["contact"] for c in queued.call_args_list], [self.primary.name])
		self.assertEqual(queued.call_args.kwargs["key"], "access_hold")

	def test_report(self):
		name = self.place()
		from estate_ops.estate_ops.report.access_holds.access_holds import execute

		self.assertIn(name, [r.name for r in execute({"company": self.company})[1]])
