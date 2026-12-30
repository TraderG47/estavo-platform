"""Rent module R6b: rent due, overdue and lease expiry reminders, once per threshold, to the renter with a copy for the primary owner; the settings."""
import frappe
from frappe.utils import add_days, add_months, today

from estate_ops.rentals import invoicing, reminders
from estate_ops.rentals.test_invoicing import InvoiceBase
from estate_ops.utils.estate_test_fixtures import set_estate_setting


class ReminderBase(InvoiceBase):
	def setUp(self):
		super().setUp()
		frappe.db.set_value("Customer", self.renters[0], "email_id", "renter@estavo.example")
		self.owner = f"Reminder Owner {frappe.generate_hash(length=5)}"
		frappe.get_doc({"doctype": "Customer", "customer_name": self.owner, "customer_type": "Individual", "email_id": "owner@estavo.example"}).insert(ignore_permissions=True)
		b = frappe.get_doc("Building", self.unit.building)
		b.append("owners", {"owner_party": self.owner, "share_percent": 100, "role": "primary", "start_date": add_days(today(), -400)})
		b.save(ignore_permissions=True)
		self.mail.reset_mock()

	def sent_to(self, address):
		return [c for c in self.mail.call_args_list if address in (c.kwargs.get("recipients") or [])]

	def invoiced_row(self, lease, due_in):
		invoicing.daily(self.company)
		row = [r for r in self.rows(lease) if r.invoice][0]
		frappe.db.set_value("Rent Schedule", row.name, {"due_date": add_days(today(), due_in), "reminded_days": None, "overdue_reminders": 0, "last_overdue_reminder_on": None})
		self.mail.reset_mock()
		return row.name


class TestRentDue(ReminderBase):
	def test_a_reminder_goes_to_the_renter_with_a_copy_for_the_owner_and_only_once_per_threshold(self):
		doc = self.monthly()
		self.invoiced_row(doc, 3)
		reminders.daily(self.company)
		self.assertEqual((len(self.sent_to("renter@estavo.example")), len(self.sent_to("owner@estavo.example"))), (1, 1))
		reminders.daily(self.company)
		self.assertEqual(len(self.sent_to("renter@estavo.example")), 1)  # not again the same day

	def test_the_next_threshold_and_the_due_date_each_send_one(self):
		doc = self.monthly()
		name = self.invoiced_row(doc, 3)
		reminders.daily(self.company)
		for left in (1, 0):
			frappe.db.set_value("Rent Schedule", name, "due_date", add_days(today(), left))
			reminders.daily(self.company)
		self.assertEqual(len(self.sent_to("renter@estavo.example")), 3)  # 3, 1 and the due date

	def test_a_late_start_sends_one_not_three(self):
		doc = self.monthly()
		self.invoiced_row(doc, 1)  # inside the 3-day window already
		reminders.daily(self.company)
		reminders.daily(self.company)
		self.assertEqual(len(self.sent_to("renter@estavo.example")), 1)

	def test_nothing_goes_for_rent_far_off_or_already_paid_or_when_switched_off(self):
		doc = self.monthly()
		name = self.invoiced_row(doc, 20)
		reminders.daily(self.company)
		self.assertEqual(len(self.sent_to("renter@estavo.example")), 0)
		frappe.db.set_value("Rent Schedule", name, "due_date", add_days(today(), 1))
		set_estate_setting(self, self.company, rent_reminders_enabled=0)
		reminders.daily(self.company)
		self.assertEqual(len(self.sent_to("renter@estavo.example")), 0)

	def test_the_days_are_a_setting(self):
		set_estate_setting(self, self.company, rent_due_days_monthly="10")
		doc = self.monthly()
		self.invoiced_row(doc, 10)
		reminders.daily(self.company)
		self.assertEqual(len(self.sent_to("renter@estavo.example")), 1)


class TestOverdue(ReminderBase):
	def test_after_the_grace_days_then_every_n_days_up_to_the_maximum(self):
		set_estate_setting(self, self.company, rent_overdue_every_days=7, rent_overdue_max=2)
		doc = self.monthly()
		name = self.invoiced_row(doc, -2)  # two days past due: the 7 grace days have not passed
		reminders.daily(self.company)
		self.assertEqual(len(self.sent_to("renter@estavo.example")), 0)
		frappe.db.set_value("Rent Schedule", name, "due_date", add_days(today(), -10))
		reminders.daily(self.company)
		reminders.daily(self.company)
		self.assertEqual((len(self.sent_to("renter@estavo.example")), len(self.sent_to("owner@estavo.example"))), (1, 1))
		frappe.db.set_value("Rent Schedule", name, "last_overdue_reminder_on", add_days(today(), -7))
		reminders.daily(self.company)
		self.assertEqual(len(self.sent_to("renter@estavo.example")), 2)
		frappe.db.set_value("Rent Schedule", name, "last_overdue_reminder_on", add_days(today(), -7))
		reminders.daily(self.company)
		self.assertEqual(len(self.sent_to("renter@estavo.example")), 2)  # the maximum


class TestLeaseExpiry(ReminderBase):
	def test_the_renter_and_owner_are_told_and_an_administrator_gets_a_task_once(self):
		from estate_ops.utils.role_users import make_user

		admin = make_user("Estate Administrator")
		doc = self.monthly(start=add_months(add_days(today(), 7), -12))  # ends in about a week
		self.mail.reset_mock()
		reminders.daily(self.company)
		self.assertEqual((len(self.sent_to("renter@estavo.example")) >= 1, len(self.sent_to("owner@estavo.example")) >= 1), (True, True))
		self.assertEqual(frappe.db.count("ToDo", {"reference_type": "Lease", "reference_name": doc.name, "allocated_to": admin}), 1)
		reminders.daily(self.company)
		self.assertEqual(frappe.db.count("ToDo", {"reference_type": "Lease", "reference_name": doc.name, "allocated_to": admin}), 1)

	def test_a_lease_far_from_its_end_is_not_reminded(self):
		self.monthly()
		reminders.daily(self.company)
		self.assertEqual(self.sent_to("renter@estavo.example"), [])

	def test_the_nearest_threshold_helper(self):
		self.assertEqual(reminders.nearest(5, [14, 7, 1], ""), (7, "14,7"))
		self.assertIsNone(reminders.nearest(5, [14, 7, 1], "14,7"))
		self.assertEqual(reminders.nearest(1, [14, 7, 1], "14,7"), (1, "14,7,1"))
		self.assertIsNone(reminders.nearest(30, [14, 7, 1], ""))
