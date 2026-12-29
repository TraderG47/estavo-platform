"""Rent module R3a: the rent schedule (rent spec 6): periods anchored to the lease start, whole terms, early ends, no deletions."""
from unittest.mock import patch

import frappe
from frappe.utils import add_days, add_months, getdate, today

from estate_ops.rentals import leases, schedule
from estate_ops.rentals.test_leases import Base

REAL_WHOLE_TERM = schedule.require_whole_term


class TestPeriods(Base):
	def test_a_monthly_lease_from_the_31st_never_drifts(self):
		rows = schedule.periods("2027-01-31", "2027-04-30", "Monthly")
		self.assertEqual([(r[1].isoformat(), r[2].isoformat()) for r in rows],
		                 [("2027-01-31", "2027-02-27"), ("2027-02-28", "2027-03-30"), ("2027-03-31", "2027-04-29"), ("2027-04-30", "2027-05-30")])

	def test_period_counts_for_each_frequency_over_two_years(self):
		for frequency, count in (("Monthly", 24), ("Quarterly", 8), ("Half-yearly", 4), ("Yearly", 2)):
			rows = schedule.periods("2027-03-15", "2029-03-14", frequency)
			self.assertEqual(len(rows), count, frequency)
			self.assertEqual(rows[-1][2], getdate("2029-03-14"), frequency)
			for (_a, _b, end), (_c, begin, _d) in zip(rows, rows[1:]):
				self.assertEqual(add_days(end, 1), begin, "no gap and no overlap")

	def test_a_whole_term_is_known_and_an_odd_one_names_the_end_dates_that_fit(self):
		self.assertEqual(schedule.whole_term("2027-01-01", "2027-12-31", "Yearly"), (True, None))
		ok, near = schedule.whole_term("2027-01-01", "2028-02-10", "Yearly")
		self.assertFalse(ok)
		self.assertEqual(near, (getdate("2027-12-31"), getdate("2028-12-31")))

	def test_a_hundred_year_monthly_lease_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			schedule.periods("2027-01-01", "2127-01-01", "Monthly")


class TestTheSchedule(Base):
	def setUp(self):
		super().setUp()
		p = patch.object(schedule, "require_whole_term", REAL_WHOLE_TERM)
		p.start()
		self.addCleanup(p.stop)

	def rows(self, lease):
		return schedule.rows_of(lease.name)

	def test_activation_makes_a_row_per_period_due_on_its_first_day(self):
		doc = self.active(rent_frequency="Quarterly", rent_amount=300000, end_date=add_days(add_months(add_days(today(), -30), 12), -1))
		rows = self.rows(doc)
		self.assertEqual([r.sequence for r in rows], [1, 2, 3, 4])
		self.assertTrue(all(r.status == "Scheduled" and r.rent_amount == 300000 and r.due_date == r.period_start for r in rows))
		self.assertEqual(rows[0].period_start, getdate(doc.start_date))
		self.assertEqual(rows[-1].period_end, getdate(doc.end_date))

	def test_a_draft_has_no_rows_and_an_odd_term_cannot_be_activated(self):
		doc = self.lease(end=add_days(today(), 335))  # one day over a whole year
		self.assertEqual(self.rows(doc), [])
		self.agreement(doc)
		with self.assertRaises(frappe.ValidationError) as caught:
			leases.activate(doc.name)
		self.assertIn("whole number", str(caught.exception))
		self.assertEqual(frappe.db.get_value("Lease", doc.name, "status"), "Draft")
		self.assertEqual(self.rows(doc), [])

	def test_rebuild_twice_changes_nothing(self):
		doc = self.active()
		first = [(r.name, r.status) for r in self.rows(doc)]
		self.assertEqual(schedule.rebuild(frappe.get_doc("Lease", doc.name)), {"made": 0, "stopped": 0, "restored": 0, "updated": 0})
		self.assertEqual([(r.name, r.status) for r in self.rows(doc)], first)

	def test_an_earlier_end_stops_the_later_periods_but_keeps_the_period_it_is_in(self):
		start = add_days(today(), -30)
		doc = self.active(rent_frequency="Monthly", rent_amount=100000, start=start, end=add_days(add_months(start, 12), -1))
		self.assertEqual(len(self.rows(doc)), 12)
		leases.change_terms(doc.name, "end_date", str(add_days(today(), 40)), "The renter is leaving")
		rows = self.rows(doc)
		kept = [r for r in rows if r.status == "Scheduled"]
		stopped = [r for r in rows if r.status == "Stopped"]
		self.assertEqual(len(kept) + len(stopped), 12)
		self.assertTrue(all(getdate(r.period_start) <= getdate(add_days(today(), 40)) for r in kept))
		self.assertTrue(all(getdate(r.period_start) > getdate(add_days(today(), 40)) for r in stopped))
		leases.change_terms(doc.name, "end_date", str(add_days(add_months(start, 12), -1)), "The renter stays after all")
		self.assertEqual({r.status for r in self.rows(doc)}, {"Scheduled"})

	def test_a_row_with_an_invoice_is_never_changed_or_stopped(self):
		start = add_days(today(), -30)
		doc = self.active(rent_frequency="Monthly", start=start, end=add_days(add_months(start, 12), -1))
		last = self.rows(doc)[-1]
		frappe.db.set_value("Rent Schedule", last.name, {"status": "Invoiced"})
		leases.change_terms(doc.name, "end_date", str(add_days(today(), 20)), "Leaving")
		self.assertEqual(frappe.db.get_value("Rent Schedule", last.name, "status"), "Invoiced")

	def test_once_rent_is_invoiced_the_frequency_and_start_cannot_change(self):
		doc = self.active()
		frappe.db.set_value("Rent Schedule", self.rows(doc)[0].name, "status", "Invoiced")
		for field, value in (("rent_frequency", "Monthly"), ("start_date", str(add_days(today(), -20)))):
			with self.assertRaises(frappe.ValidationError):
				leases.change_terms(doc.name, field, value, "A change")

	def test_a_later_end_that_is_not_a_whole_period_is_refused(self):
		doc = self.active()
		with self.assertRaises(frappe.ValidationError):
			leases.change_terms(doc.name, "end_date", str(add_days(doc.end_date, 20)), "Extend a little")
		leases.change_terms(doc.name, "end_date", str(add_days(add_months(doc.start_date, 24), -1)), "Extend a year")
		self.assertEqual(len(self.rows(doc)), 2)

	def test_the_daily_job_gives_a_live_lease_without_rows_its_schedule(self):
		doc = self.active()
		frappe.db.delete("Rent Schedule", {"lease": doc.name})
		self.assertEqual(self.rows(doc), [])
		leases.daily()
		self.assertEqual(len(self.rows(doc)), 1)

	def test_rows_are_records_that_nobody_deletes_and_no_estate_role_writes(self):
		doc = self.active()
		row = frappe.get_doc("Rent Schedule", self.rows(doc)[0].name)
		with self.assertRaises(frappe.ValidationError):
			row.delete()
		meta = frappe.get_meta("Rent Schedule")
		for perm in meta.permissions:
			self.assertFalse(perm.write or perm.create or perm.delete, perm.role)
