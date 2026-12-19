"""Move-in / move-out addendum, phase 2: landlord portal, clearance and override, money on departure, short-lets, change
of ownership, unit register items, and the named service users."""

import importlib
import secrets
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.utils import add_days, add_months, flt, get_first_day, getdate, today

from estate_ops.billing import credit as credit_mod
from estate_ops.billing import levy, monthly, transfers
from estate_ops.estate_ops.report.refunds_due import refunds_due
from estate_ops.payments.test_payments import Base as PaymentsBase
from estate_ops.portal import accounts, landlord, moveout, onboarding, ownership, shortlet
from estate_ops.portal.test_lifecycle import LifecycleBase
from estate_ops.utils import lifecycle, system_user
from estate_ops.utils.address import unit_address
from estate_ops.utils.estate_test_fixtures import make_contact, make_customer, make_invoice, make_unit, pay_invoice, unique_phone
from estate_ops.utils.role_users import as_user
from estate_ops.whatsapp import commands, webhook
from estate_ops.whatsapp.contacts import resolve_owner

ALL_ON = {switch: 1 for switch in lifecycle.SWITCHES}
ENQUEUE = patch("estate_ops.whatsapp.notify._enqueue")


def resolve_landlord(phone):
	record = resolve_owner(phone)
	return (record.contact, record.customer) if record else (None, None)


class Phase2Base(LifecycleBase):
	def setUp(self):
		super().setUp()
		self.settings(**ALL_ON)
		self.sent = ENQUEUE.start()
		self.addCleanup(ENQUEUE.stop)
		self.owner = make_contact("Owner", unique_phone())
		self.owner_customer = make_customer(f"Landlord {secrets.token_hex(4)}")
		self.owner.append("links", {"link_doctype": "Customer", "link_name": self.owner_customer.name})
		self.owner.save(ignore_permissions=True)
		# these tests are about an owner recorded on the unit: a building with units owned separately (decision 43)
		frappe.db.set_value("Building", self.unit.building, "building_type", "Flats")
		self.own(self.unit)

	def own(self, unit):
		frappe.db.set_value("Unit", unit.name, {"owner_customer": self.owner_customer.name, "owner_contact": self.owner.name})
		unit.reload()

	def keys_sent(self):
		return [c.kwargs.get("key") for c in self.sent.call_args_list]

	def landlord_user(self):
		return landlord.ensure_login(self.owner.name)

	def initiate(self, days=0, unit=None, row=None):
		unit = unit or self.unit
		row = row or self.row(self.primary, unit)
		return moveout.initiate(unit.name, row.name, add_days(today(), days))["name"]

	def request(self, name):
		return frappe.get_doc("Move Out Request", name)

	def cleared(self, days=0):
		name = self.initiate(days)
		with as_user(self.landlord_user()):
			moveout.landlord_clear(name)
		return name

	def bill(self, amount=5000, customer=None, unit=None):
		return make_invoice(self.company, (customer or self.customer).name, (unit or self.unit).name, add_days(today(), -1), amount)

	def advance(self, amount, customer=None):
		from erpnext.accounts.party import get_party_account

		customer = (customer or self.customer).name
		entry = frappe.get_doc({"doctype": "Payment Entry", "payment_type": "Receive", "company": self.company, "posting_date": today(),
			"party_type": "Customer", "party": customer, "paid_from": get_party_account("Customer", customer, self.company),
			"paid_to": self.bank(), "paid_amount": amount, "received_amount": amount, "reference_no": "T", "reference_date": today()})
		entry.insert(ignore_permissions=True)
		entry.submit()
		return entry

	def bank(self):
		return frappe.db.get_value("Account", {"company": self.company, "account_type": ["in", ["Cash", "Bank"]], "is_group": 0}, "name")

	def outstanding(self, customer):
		return flt(frappe.db.sql("select sum(outstanding_amount) from `tabSales Invoice` where customer = %s and docstatus = 1", customer.name)[0][0])


class TestServiceUsers(Phase2Base):
	def test_users_are_disabled_and_hold_no_role(self):
		system_user.ensure()
		for user in system_user.USERS:
			self.assertEqual(frappe.db.get_value("User", user, "enabled"), 0)
			self.assertFalse(frappe.db.exists("Has Role", {"parent": user, "parenttype": "User"}))

	def test_a_whatsapp_yes_is_saved_as_the_whatsapp_service_not_guest(self):
		row = self.row(self.member)
		frappe.db.set_value("Unit Occupant", row.name, "whatsapp_verified", 0)
		log = frappe.get_doc({"doctype": "WhatsApp Message Log", "message_id": secrets.token_hex(8),
			"phone_number": self.member.phone_nos[0].phone, "message_body": "YES"}).insert(ignore_permissions=True)
		frappe.set_user("Guest")
		with patch.object(commands, "send_reply"):
			webhook.process_message(log.name)
		self.assertEqual(frappe.session.user, "Guest")
		self.assertEqual(frappe.db.get_value("Unit Occupant", row.name, "whatsapp_verified"), 1)
		self.assertEqual(frappe.db.get_value("Unit", self.unit.name, "modified_by"), system_user.WHATSAPP)

	def test_unit_has_no_guest_permission(self):
		for right in ("read", "write", "create", "delete"):
			self.assertFalse(frappe.has_permission("Unit", right, user="Guest"), right)


class TestLandlordPortal(Phase2Base):
	def test_login_creates_a_landlord_login_that_sees_only_its_units(self):
		other, other_customer, _ = self.household()
		phone = self.owner.phone_nos[0].phone
		self.assertEqual(resolve_landlord(phone), (self.owner.name, self.owner_customer.name))
		_cmd, reply = commands.dispatch(self.owner.name, self.owner_customer.name, "LOGIN")
		self.assertIn("log in", reply[0])
		user = frappe.db.get_value("Contact", self.owner.name, "user")
		self.assertEqual([p.unit for p in landlord.properties(user)], [self.unit.name])
		self.assertEqual([a["customer"] for a in accounts.accounts_for_user(user)], [self.owner_customer.name])
		with as_user(user), self.assertRaises(frappe.PermissionError):
			landlord.require_owner_of(other.name)

	def test_my_properties_renders_and_its_forms_post(self):
		self.bill(2500, customer=self.owner_customer)
		name = self.initiate()
		ownership.allow(self.unit.name)
		page = importlib.import_module("estate_ops.www.my-estate.properties")

		def open_page(post=False, **form):
			frappe.local.form_dict = frappe._dict(form)
			frappe.local.response = frappe._dict()
			frappe.local.request = SimpleNamespace(method="POST" if post else "GET", path="/my-estate/properties", headers={}, cookies={}, args={})
			try:
				context = page.get_context(frappe._dict())
				template = frappe.get_template("www/my-estate/properties.html")  # the page body; the site frame needs a full request
				return "".join(template.blocks["estate_body"](template.new_context(dict(context))))
			finally:
				frappe.local.request = None

		with as_user(self.landlord_user()):
			html = open_page()
			for text in (unit_address(self.unit.name), "2,500", "Cleared for exit", "Change of ownership"):
				self.assertIn(text, html)
			with self.assertRaises(frappe.Redirect), patch.object(frappe.db, "rollback"):  # the page rolls back; the test keeps its data
				open_page(post=True, action="clear_exit", request=name)  # not ticked: nothing happens
			self.assertEqual(self.request(name).status, moveout.AWAITING)
			with self.assertRaises(frappe.Redirect):
				open_page(post=True, action="clear_exit", request=name, cleared="1")
		self.assertEqual(self.request(name).status, moveout.CLEARED)
		with as_user(self.staff("Customer", user_type="Website User")), self.assertRaises(frappe.PermissionError):
			open_page()

	def test_switched_off_a_unit_owner_is_not_a_portal_landlord(self):
		user = self.landlord_user()
		self.settings(enable_landlord_portal=0, enable_landlord_clearance=0, enable_clearance_override=0, enable_ownership_change=0)
		self.assertEqual(landlord.owned_units(self.owner.name), [])
		self.assertEqual(resolve_landlord(self.owner.phone_nos[0].phone)[0], self.owner.name)  # still recognised for WhatsApp
		self.assertEqual(landlord.properties(user), [])

	def test_a_household_member_linked_to_the_owner_account_is_not_the_landlord(self):
		frappe.db.set_value("Unit", self.unit.name, {"owner_customer": self.customer.name, "owner_contact": self.member.name})
		self.assertEqual(landlord.owned_units(self.member.name), [])


class TestClearance(Phase2Base):
	def test_complete_waits_for_the_landlord_who_clears_it_on_the_portal(self):
		name = self.initiate()
		self.assertEqual(self.request(name).status, moveout.AWAITING)
		self.assertIn("moveout_clearance_request", self.keys_sent())
		with self.assertRaisesRegex(frappe.ValidationError, "cleared"):
			moveout.complete(name)
		with as_user(self.staff("Customer", user_type="Website User")), self.assertRaises(frappe.PermissionError):
			moveout.landlord_clear(name)
		with as_user(self.landlord_user()):
			self.assertEqual([r.name for r in landlord.properties()[0].awaiting], [name])
			moveout.landlord_clear(name)
		doc = self.request(name)
		self.assertEqual(doc.status, moveout.CLEARED)
		self.assertIn("Cleared by Owner", doc.clearance_line)
		self.assertIn("moveout_cleared", self.keys_sent())

	def test_only_the_estate_president_overrides_with_a_reason(self):
		name = self.initiate()
		for role in ("Estate Administrator", "System Manager"):
			with as_user(self.staff(role)), self.assertRaisesRegex(frappe.PermissionError, "Only the Estate President"):
				moveout.override(name, "Unreachable")
		with self.assertRaisesRegex(frappe.PermissionError, "Only the Estate President"):
			moveout.override(name, "Unreachable")  # Administrator
		president = self.staff("Estate President")
		with as_user(president), self.assertRaisesRegex(frappe.ValidationError, "reason"):
			moveout.override(name, " ")
		with as_user(president):
			moveout.override(name, "Landlord unreachable after 5 reminders")
		doc = self.request(name)
		self.assertEqual(doc.status, moveout.OVERRIDDEN)
		self.assertIn("Estate President override", doc.clearance_line)
		self.assertIn("moveout_override_notice", self.keys_sent())
		self.assertTrue(frappe.db.exists("Staff Action Log", {"reference_name": name, "outcome": "Clearance override"}))
		self.assertTrue(frappe.db.exists("Comment", {"reference_doctype": "Unit", "reference_name": self.unit.name, "content": ["like", "%unreachable%"]}))

	def test_override_switched_off(self):
		name = self.initiate()
		self.settings(enable_clearance_override=0)
		with as_user(self.staff("Estate President")), self.assertRaisesRegex(frappe.ValidationError, "switched off"):
			moveout.override(name, "x")

	def test_reminders_stop_at_the_maximum(self):
		self.settings(landlord_reminder_max=1)
		name = self.initiate()
		frappe.db.set_value("Move Out Request", name, "initiated_on", add_days(today(), -3))
		self.sent.reset_mock()
		moveout.remind_landlords()
		frappe.db.set_value("Move Out Request", name, "last_reminder_on", add_days(today(), -1))
		moveout.remind_landlords()
		self.assertEqual(self.keys_sent().count("moveout_clearance_request"), 1)

	def test_switching_clearance_off_clears_what_is_waiting_without_telling_the_landlord(self):
		name = self.initiate()
		self.sent.reset_mock()
		doc = frappe.get_doc("Estate Settings", self.company)
		doc.enable_landlord_clearance = doc.enable_clearance_override = 0
		doc.lifecycle_change_reason = "Test"
		doc.flags.ignore_permissions = True
		doc.save()
		self.assertEqual(self.request(name).status, moveout.CLEARED)
		self.assertEqual(self.request(name).clearance_line, "Clearance switched off in Estate Settings")
		self.assertEqual(self.keys_sent(), [])

	def test_a_tenant_unit_with_no_owner_is_refused(self):
		unit, _customer, contact = self.household()
		with self.assertRaisesRegex(frappe.ValidationError, "unit's owner"):
			moveout.initiate(unit.name, self.row(contact, unit).name, today())

	def test_number_card(self):
		before = moveout.awaiting_landlord_count()["value"]
		self.initiate()
		self.assertEqual(moveout.awaiting_landlord_count()["value"], before + 1)


class TestDebtTransfer(Phase2Base):
	def test_unpaid_balance_moves_to_the_owner_once_and_can_be_paid(self):
		self.bill(5000)
		name = self.cleared()
		moveout.complete(name)
		doc = self.request(name)
		self.assertEqual(flt(doc.debt_amount), 5000)
		self.assertEqual(self.outstanding(self.customer), 0)
		self.assertEqual(frappe.db.get_value("Customer", self.customer.name, "disabled"), 1)
		rows = frappe.get_all("Journal Entry Account", filters={"parent": doc.debt_journal_entry}, fields=["unit", "building", "party"])
		self.assertEqual({r.unit for r in rows}, {self.unit.name})
		self.assertEqual({r.party for r in rows}, {self.customer.name, self.owner_customer.name})
		self.assertIn("transferred to the landlord", doc.balance_line)
		self.assertIn("moveout_debt_transfer", self.keys_sent())
		debts = transfers.open_debts(self.owner_customer.name)
		self.assertEqual([(d.name, flt(d.outstanding_amount), d.unit) for d in debts], [(doc.debt_journal_entry, 5000, self.unit.name)])
		_cmd, reply = commands.dispatch(self.owner.name, self.owner_customer.name, "BALANCE")
		self.assertIn("5,000", reply[0])
		self.assertEqual(landlord.properties(self.landlord_user())[0].balance, 5000)

		transfers.settle_on_departure(self.request(name))  # re-running never posts twice
		self.assertEqual(frappe.db.count("Journal Entry", {"user_remark": ["like", f"%{name}%"]}), 1)

		self.advance(5000, self.owner_customer)  # an unallocated payment settles it
		self.assertEqual(transfers.open_debts(self.owner_customer.name), [])

	def test_switched_off_the_debt_stays_with_the_former_resident(self):
		self.settings(enable_tenant_debt_transfer=0)
		self.bill(5000)
		name = self.cleared()
		moveout.complete(name)
		self.assertFalse(self.request(name).debt_journal_entry)
		self.assertEqual(self.outstanding(self.customer), 5000)
		self.assertEqual(frappe.db.get_value("Customer", self.customer.name, "estate_former_resident_debt"), 1)

	def test_a_block_without_landlord_clearance_transfers_nothing(self):
		block = frappe.get_doc({"doctype": "Block", "block_name": f"Community {secrets.token_hex(4)}", "company": self.company,
			"requires_landlord_clearance": 0}).insert(ignore_permissions=True)
		frappe.db.set_value("Building", self.unit.building, "block", block.name)
		self.bill(400)
		name = self.initiate()
		self.assertEqual(self.request(name).status, moveout.CLEARED)
		moveout.complete(name)
		self.assertFalse(self.request(name).debt_journal_entry)
		self.assertEqual(self.outstanding(self.customer), 400)

	def test_nothing_moves_before_the_date_but_the_form_says_what_will(self):
		self.bill(5000)
		name = self.cleared(days=10)
		moveout.complete(name)
		doc = self.request(name)
		self.assertFalse(doc.debt_journal_entry)
		self.assertIn("to be transferred", doc.balance_line)


class TestCreditRefund(Phase2Base):
	def move_out_in_credit(self, amount=3000):
		self.accountant = self.staff("Finance Office")
		self.advance(amount)
		name = self.cleared()
		moveout.complete(name)
		return name

	def test_credit_becomes_a_refund_owed_and_is_recorded_when_paid(self):
		name = self.move_out_in_credit()
		doc = self.request(name)
		self.assertEqual(flt(doc.credit_amount), 3000)
		self.assertEqual(doc.refund_status, "Due")
		self.assertEqual(credit_mod.credit(self.customer.name), 0)
		self.assertEqual(getdate(doc.refund_due_date), transfers.working_days_after(self.company, today(), 10))
		self.assertIn("Refund due to you", doc.balance_line)
		self.assertTrue(frappe.db.exists("ToDo", {"reference_name": name, "allocated_to": self.accountant, "status": "Open"}))
		_cols, rows = refunds_due.execute({"company": self.company})
		self.assertEqual([r.status for r in rows if r.name == name], ["Due"])

		with as_user(self.staff("Estate Office")), self.assertRaises(frappe.PermissionError):
			transfers.record_refund_paid(name, "TRF-1", today(), self.bank())
		with as_user(self.accountant):
			with self.assertRaisesRegex(frappe.ValidationError, "reference"):
				transfers.record_refund_paid(name, "", today(), self.bank())
			transfers.record_refund_paid(name, "TRF-1", today(), self.bank(), 3000)
		doc = self.request(name)
		self.assertEqual((doc.refund_status, doc.refund_reference), ("Paid", "TRF-1"))
		account = transfers.ensure_refunds_account(self.company)
		balance = frappe.db.sql("select sum(credit - debit) from `tabGL Entry` where account = %s and voucher_no in %s and is_cancelled = 0",
			(account, (doc.refund_journal_entry, doc.refund_payment_entry)))[0][0]
		self.assertEqual(flt(balance), 0)
		self.assertFalse(frappe.db.exists("ToDo", {"reference_name": name, "status": "Open"}))

	def test_working_days_skip_weekends_and_holidays(self):
		friday = getdate("2026-12-04")
		self.assertEqual(str(transfers.working_days_after(self.company, friday, 1)), "2026-12-07")
		holidays = frappe.get_doc({"doctype": "Holiday List", "holiday_list_name": f"H {secrets.token_hex(4)}", "from_date": "2026-01-01",
			"to_date": "2026-12-31", "holidays": [{"holiday_date": "2026-12-07", "description": "x"}]}).insert(ignore_permissions=True)
		frappe.db.set_value("Company", self.company, "default_holiday_list", holidays.name)
		self.assertEqual(str(transfers.working_days_after(self.company, friday, 1)), "2026-12-08")

	def test_switched_off_the_credit_stays_on_the_account(self):
		self.settings(enable_credit_refund=0)
		name = self.move_out_in_credit()
		self.assertFalse(self.request(name).refund_journal_entry)
		self.assertEqual(credit_mod.credit(self.customer.name), 3000)
		self.assertEqual(frappe.db.get_value("Customer", self.customer.name, "disabled"), 0)

	def test_overdue_reminder_once_a_day(self):
		self.settings(notifications_enabled=1)
		name = self.move_out_in_credit()
		frappe.db.set_value("Move Out Request", name, "refund_due_date", add_days(today(), -1))
		with patch("frappe.sendmail") as mail:
			transfers.remind_refunds()
			transfers.remind_refunds()
		self.assertEqual(sum("OVERDUE" in c.kwargs["subject"] for c in mail.call_args_list), 1)


class TestShortLet(Phase2Base):
	def test_declaring_grants_special_codes_and_a_move_out_ends_it(self):
		shortlet.set_short_let(self.unit.name, 1)
		self.assertEqual(self.row(self.primary).can_generate_special_codes, 1)
		with self.assertRaisesRegex(frappe.ValidationError, "short-let"):
			doc = frappe.get_doc("Estate Settings", self.company)
			doc.enable_short_let, doc.lifecycle_change_reason = 0, "x"
			doc.flags.ignore_permissions = True
			doc.save()
		name = self.initiate()
		doc = self.request(name)
		self.assertEqual((doc.status, doc.clearance_line, doc.short_let), (moveout.CLEARED, moveout.SHORT_LET_LINE, 1))
		self.assertIsNone(moveout.complete(name)["exit_form"])
		self.assertEqual(frappe.db.get_value("Unit", self.unit.name, "is_short_let"), 0)

	def test_ending_it_takes_back_only_what_it_gave(self):
		shortlet.set_short_let(self.unit.name, 1)
		shortlet.set_short_let(self.unit.name, 0)
		self.assertEqual(self.row(self.primary).can_generate_special_codes, 0)

	def test_the_flag_changes_only_through_the_action_and_the_switch(self):
		doc = frappe.get_doc("Unit", self.unit.name)
		doc.is_short_let = 1
		with self.assertRaises(frappe.PermissionError):
			doc.save(ignore_permissions=True)
		self.settings(enable_short_let=0)
		with self.assertRaisesRegex(frappe.ValidationError, "switched off"):
			shortlet.set_short_let(self.unit.name, 1)


class TestOwnershipChange(Phase2Base):
	def submit(self, effective=0):
		ownership.allow(self.unit.name)
		self.phone = unique_phone()
		with as_user(self.landlord_user()):
			return ownership.submit(self.unit.name, add_days(today(), effective), [
				{"first_name": "New", "last_name": "Owner", "whatsapp": self.phone, "email": ""}])

	def test_hidden_until_allowed_and_expires(self):
		self.assertFalse(ownership.state_for_owner(self.unit.name)["allowed"])
		ownership.allow(self.unit.name)
		self.assertTrue(ownership.state_for_owner(self.unit.name)["allowed"])
		frappe.db.set_value("Unit", self.unit.name, "ownership_change_allowed_until", add_days(today(), -1))
		self.assertFalse(ownership.state_for_owner(self.unit.name)["allowed"])

	def test_a_single_unit_buildings_owner_changes_on_the_building(self):
		frappe.db.set_value("Unit", self.unit.name, {"owner_customer": None, "owner_contact": None})
		frappe.db.set_value("Building", self.unit.building, {"building_type": "Standalone", "owner_customer": self.owner_customer.name,
			"owner_contact": self.owner.name})
		new_owner = ownership.approve(self.submit())
		self.assertEqual(frappe.db.get_value("Building", self.unit.building, "owner_customer"), new_owner)
		self.assertFalse(frappe.db.get_value("Unit", self.unit.name, "owner_customer"))
		self.assertEqual(landlord.effective_owner(self.unit.name)[0], new_owner)
		self.assertEqual(landlord.owned_units(self.owner.name), [])
		history = frappe.get_doc("Unit", self.unit.name).ownership_history
		self.assertEqual([(r.owner_customer, bool(r.to_date)) for r in history][-2:], [(self.owner_customer.name, True), (new_owner, False)])
		self.assertTrue(frappe.get_all("Staff Action Log", filters={"reference_doctype": "Building", "reference_name": self.unit.building, "customer": new_owner}))

	def test_approval_waits_for_the_bills_then_swaps_the_owner(self):
		name = self.submit()
		invoice = self.bill(2000, customer=self.owner_customer)
		with self.assertRaisesRegex(frappe.ValidationError, "Outstanding owner bills"):
			ownership.approve(name)
		pay_invoice(invoice, 2000)
		user = frappe.db.get_value("Contact", self.owner.name, "user")
		new_owner = ownership.approve(name)
		unit = frappe.get_doc("Unit", self.unit.name)
		self.assertEqual(unit.owner_customer, new_owner)
		self.assertNotEqual(new_owner, self.owner_customer.name)
		self.assertEqual(landlord.owned_units(self.owner.name), [])
		self.assertEqual(frappe.db.get_value("User", user, "enabled"), 0)
		for key in ("ownership_change_submitted", "ownership_change_approved", "new_owner_welcome", "owner_changed_tenant_notice"):
			self.assertIn(key, self.keys_sent())
		self.assertTrue(frappe.db.exists("Staff Action Log", {"reference_name": unit.name, "outcome": "Owner changed"}))

	def test_not_before_the_effective_date_and_reject_needs_a_reason(self):
		name = self.submit(effective=5)
		with self.assertRaisesRegex(frappe.ValidationError, "effective date"):
			ownership.approve(name)
		with self.assertRaisesRegex(frappe.ValidationError, "reason"):
			ownership.reject(name, "")
		self.assertEqual(ownership.reject(name, "Documents missing"), "Rejected")

	def test_a_building_owner_changing_one_unit_keeps_the_others(self):
		frappe.db.set_value("Building", self.unit.building, {"owner_customer": self.owner_customer.name, "owner_contact": self.owner.name,
			"owner_first_name": "Old", "building_type": "Flats"})
		frappe.db.set_value("Unit", self.unit.name, {"owner_customer": None, "owner_contact": None, "unit_type": "Flat"})
		other = frappe.get_doc({"doctype": "Unit", "unit_name": f"Second {secrets.token_hex(4)}", "company": self.company,
			"building": self.unit.building, "unit_type": "Flat"}).insert(ignore_permissions=True)
		first = ownership.approve(self.submit())
		self.assertEqual(landlord.effective_owner(self.unit.name)[0], first)
		self.assertEqual(landlord.effective_owner(other.name), (self.owner_customer.name, self.owner.name))
		self.assertEqual([r.unit for r in landlord.owned_units(self.owner.name)], [other.name])

	def test_switching_off_withdraws_open_permissions(self):
		ownership.allow(self.unit.name)
		doc = frappe.get_doc("Estate Settings", self.company)
		doc.enable_ownership_change, doc.lifecycle_change_reason = 0, "x"
		doc.flags.ignore_permissions = True
		doc.save()
		self.assertFalse(frappe.db.get_value("Unit", self.unit.name, "ownership_change_allowed_until"))
		with self.assertRaisesRegex(frappe.ValidationError, "switched off"):
			ownership.allow(self.unit.name)


class TestUnitRegisterItems(Phase2Base):
	def vacant(self, **kwargs):
		return make_unit(self.company, unit_type="Standalone", building_type="Standalone", owner_customer=self.owner_customer.name, **kwargs)

	def lines(self, unit):
		settings = frappe.get_doc("Estate Settings", self.company)
		return monthly.fee_lines(frappe.get_doc("Unit", unit.name), settings), settings

	def test_a_vacant_unit_is_billed_only_its_own_vacant_charge_to_the_owner(self):
		unit = self.vacant()
		lines, settings = self.lines(unit)
		self.assertEqual(lines, [])
		for row in settings.default_charges:
			row.if_unit_vacant = "Bill the owner"  # the old per-charge rule is no longer used for vacancy
		self.assertEqual(monthly.fee_lines(frappe.get_doc("Unit", unit.name), settings), [])
		doc = frappe.get_doc("Unit", unit.name)
		doc.vacant_charge, doc.vacant_charge_note = 4000, "Owner away"
		doc.save(ignore_permissions=True)
		lines = monthly.fee_lines(frappe.get_doc("Unit", unit.name), settings)
		self.assertEqual([(l["item"], l["amount"], l["billed_party"], l["charge_kind"]) for l in lines], [("Vacant unit charge", 4000, "Owner", "Estate")])
		self.assertFalse({l["item"] for l in lines} & set(frappe.get_all("Item", filters={"estate_access_code_charge": 1}, pluck="name")))

	def test_levy_skips_vacant_units_but_bills_plots(self):
		unit = self.vacant()
		building = frappe.get_doc({"doctype": "Building", "building_name": f"Plot {secrets.token_hex(4)}", "company": self.company,
			"building_type": "Undeveloped plot", "owner_customer": self.owner_customer.name}).insert(ignore_permissions=True)
		plot = frappe.get_doc({"doctype": "Unit", "unit_name": f"Plot unit {secrets.token_hex(4)}", "company": self.company,
			"building": building.name, "unit_type": "Plot"}).insert(ignore_permissions=True)
		run = frappe._dict(name="X", status="Draft", billed_party="Owner", company=self.company, item="Monthly estate dues", amount=100,
			due_date=add_days(today(), 30), levy="Gate")
		billed = []
		with patch("frappe.get_doc", side_effect=_levy_doc(run, frappe.get_doc)), patch.object(levy, "target_units", return_value=[unit.name, plot.name]), \
				patch.object(levy, "make_invoice", side_effect=lambda c, u, *a, **k: billed.append(u.name) or frappe._dict(name="INV")), \
				patch.object(frappe.db, "set_value"):
			result = levy.run_levy("X")
		self.assertEqual(billed, [plot.name])
		self.assertIn("vacant, not billed", result["exceptions"][0])
		with self.assertRaisesRegex(Exception, "plot cannot"):
			onboarding.onboard_resident(plot.name, "A", "B", unique_phone(), "Primary Resident")

	def test_estate_office_keeps_units_and_the_administrator_the_estate_layout(self):
		"""Spec 10: the Estate Office keeps the units; blocks and buildings (the estate's layout) are the Administrator's."""
		office, admin = self.staff("Estate Office"), self.staff("Estate Administrator")
		for doctype in ("Block", "Building", "Unit"):
			self.assertTrue(frappe.has_permission(doctype, "read", user=office), doctype)
			for right in ("write", "create"):
				self.assertEqual(frappe.has_permission(doctype, right, user=office), doctype == "Unit", (doctype, right))
				self.assertTrue(frappe.has_permission(doctype, right, user=admin), (doctype, right))

	def test_the_building_name_is_used_in_addresses_when_filled_in(self):
		unit, _customer, _contact = self.household(unit_type="Flat", unit_label="Flat 4")
		self.assertEqual(unit_address(unit.name), f"{unit.building}, Flat 4")
		frappe.db.set_value("Building", unit.building, "display_name", "Banana")
		self.assertEqual(unit_address(unit.name), "Banana, Flat 4")


def _levy_doc(run, real):
	def get_doc(*args, **kwargs):
		return run if args[:2] == ("Levy Run", "X") else real(*args, **kwargs)

	return get_doc


class TestOnlinePaymentOfATransferredDebt(PaymentsBase):
	def test_the_owner_pays_it_by_the_online_webhook(self):
		tenant = make_customer(f"Tenant {frappe.generate_hash(length=6)}")
		invoice = make_invoice(self.company, tenant.name, self.unit.name, first_of_last_month(), 5000)
		frappe.db.set_value("Unit", self.unit.name, "owner_customer", self.customer.name)
		request = frappe.get_doc({"doctype": "Move Out Request", "company": self.company, "unit": self.unit.name, "customer": tenant.name,
			"person_name": "T", "move_type": "Household", "expected_date": today(), "status": "Completed"}).insert(ignore_permissions=True)
		transfers._transfer_debt(request, self.customer.name)
		self.assertEqual(frappe.db.get_value("Sales Invoice", invoice.name, "outstanding_amount"), 0)
		txn = self.session("everything")
		(code, detail), _payload = self.pay(txn)
		self.assertEqual((code, detail), (200, "applied"))
		self.assertEqual(transfers.open_debts(self.customer.name), [])


def first_of_last_month():
	return get_first_day(add_months(today(), -1))
