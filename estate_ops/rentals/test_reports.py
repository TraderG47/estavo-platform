"""Rent module R6a: the rental reports (occupancy board, vacancy, rent roll, arrears, lease calendar, occupancy rate and its monthly snapshot)."""
from unittest.mock import patch

import frappe
from frappe.utils import add_days, add_months, flt, get_last_day, getdate, today

from estate_ops.rentals import offers, quits, reports, reviews
from estate_ops.rentals.test_invoicing import InvoiceBase
from estate_ops.utils.estate_test_fixtures import make_invoice, make_unit


class ReportBase(InvoiceBase):
	def setUp(self):
		super().setUp()
		self.f = frappe._dict(company=self.company, building=self.unit.building)

	def rows(self, fn, **kw):
		_cols, data = getattr(reports, fn)(frappe._dict(self.f, **kw))
		return data

	def row_of(self, data, **match):
		return next((r for r in data if all(r.get(k) == v for k, v in match.items())), None)


class TestBoardAndVacancy(ReportBase):
	def test_a_vacant_unit_shows_its_asking_rent_and_days_vacant(self):
		frappe.db.set_value("Unit", self.unit.name, {"asking_rent": 120000, "asking_frequency": "monthly", "vacant_since": add_days(today(), -30)})
		row = self.row_of(self.rows("occupancy_board"), unit=self.unit.name)
		self.assertEqual((row["status"], flt(row["rent"]), row["days_vacant"], row["renter"]), ("Vacant", 120000.0, 30, ""))

	def test_a_let_unit_shows_the_renter_the_rent_in_force_and_the_end_date(self):
		doc = self.monthly()
		row = self.row_of(self.rows("occupancy_board"), unit=self.unit.name)
		self.assertEqual((row["status"], flt(row["rent"]), row["frequency"], getdate(row["ends"])), ("Occupied", 250000.0, "Monthly", getdate(doc.end_date)))
		self.assertTrue(row["renter"])

	def test_a_unit_on_notice_shows_the_quit_date_not_the_lease_end(self):
		doc = self.monthly()
		with patch.object(quits, "_tell_renter"):
			name = quits.create(doc.name, "Landlord needs the unit", str(add_months(today(), 2)))["name"]
			quits.serve(name)
		row = self.row_of(self.rows("occupancy_board"), unit=self.unit.name)
		self.assertEqual((row["status"], getdate(row["ends"])), ("Notice served", getdate(add_months(today(), 2))))

	def test_the_vacancy_report_lists_only_vacant_units_longest_first_with_the_rent_lost(self):
		other = make_unit(self.company, lettable=1, building=self.unit.building)
		frappe.db.set_value("Unit", self.unit.name, {"asking_rent": 100000, "asking_frequency": "monthly", "vacant_since": add_days(today(), -61)})
		frappe.db.set_value("Unit", other.name, {"asking_rent": 1200000, "asking_frequency": "yearly", "vacant_since": add_days(today(), -10)})
		data = self.rows("vacancy_report")
		self.assertEqual([r["unit"] for r in data][:2], [self.unit.name, other.name])
		self.assertAlmostEqual(data[0]["lost"], round(100000 * 61 / 30.4375, 2), places=2)
		self.assertAlmostEqual(data[1]["lost"], round(100000 * 10 / 30.4375, 2), places=2)  # a yearly rent is a twelfth a month

	def test_a_let_unit_is_not_in_the_vacancy_report(self):
		self.monthly()
		self.assertIsNone(self.row_of(self.rows("vacancy_report"), unit=self.unit.name))


class TestRollAndArrears(ReportBase):
	def test_the_rent_roll_shows_rent_in_force_after_a_review_and_the_next_due_date(self):
		doc = self.monthly()
		row = self.row_of(self.rows("rent_roll"), lease=doc.name)
		self.assertEqual((flt(row["rent"]), row["frequency"], row["status"]), (250000.0, "Monthly", "Active"))
		self.assertTrue(row["next_due"])
		frappe.db.set_value("Lease", doc.name, "deposit_amount", 100000)
		self.assertEqual(flt(self.row_of(self.rows("rent_roll"), lease=doc.name)["deposit"]), 100000.0)

	def test_arrears_are_grouped_by_renter_and_age(self):
		for days, amount in ((10, 1000), (45, 2000), (75, 4000), (200, 8000)):
			make_invoice(self.company, self.renters[0], self.unit.name, add_days(today(), -days), amount, kind="Rent")
		row = self.row_of(self.rows("rent_arrears"), renter=self.renters[0])
		self.assertEqual([flt(row[f"b{i}"]) for i in range(4)], [1000.0, 2000.0, 4000.0, 8000.0])
		self.assertEqual(flt(row["total"]), 15000.0)

	def test_arrears_leave_out_estate_charges_paid_invoices_and_rent_not_yet_due(self):
		make_invoice(self.company, self.renters[0], self.unit.name, add_days(today(), -10), 500, kind="Estate")
		make_invoice(self.company, self.renters[0], self.unit.name, add_days(today(), 10), 700, kind="Rent")
		self.assertIsNone(self.row_of(self.rows("rent_arrears"), renter=self.renters[0]))

	def test_age_bands(self):
		self.assertEqual([reports.age_band(d) for d in (0, 30, 31, 60, 61, 90, 91, 400)], ["0-30 days", "0-30 days", "31-60 days", "31-60 days", "61-90 days", "61-90 days", "Over 90 days", "Over 90 days"])


class TestCalendar(ReportBase):
	def test_expiries_quit_dates_new_rents_and_offers_are_listed_by_date(self):
		doc = self.monthly(start=add_months(add_days(today(), 30), -12))  # ends in about 30 days
		with patch.object(quits, "_tell_renter"), patch.object(reviews, "_tell_renter"), patch.object(offers, "_tell_renter"):
			offers.serve(offers.create(doc.name, str(add_days(add_months(add_days(doc.end_date, 1), 12), -1))))
		data = self.rows("lease_calendar")
		whats = [r["what"] for r in data]
		self.assertIn("Lease ends", whats)
		self.assertIn("Renewal offer closes", whats)
		self.assertEqual([getdate(r["on"]) for r in data], sorted(getdate(r["on"]) for r in data))

	def test_a_lease_ending_in_a_year_is_not_in_the_next_120_days(self):
		self.monthly()
		self.assertNotIn("Lease ends", [r["what"] for r in self.rows("lease_calendar")])


class TestOccupancyRate(ReportBase):
	def test_the_rate_counts_let_units_over_lettable_ones(self):
		make_unit(self.company, lettable=1, building=self.unit.building)  # a second, vacant unit in the building
		self.monthly()
		units, held = reports.rate_now(self.company, self.unit.building)[self.unit.building]
		self.assertEqual((units, held), (2, 1))

	def test_a_snapshot_is_taken_only_on_the_last_day_of_the_month_and_only_once(self):
		self.monthly()
		last = getdate(get_last_day(today()))
		self.assertEqual(reports.take_snapshot(self.company, add_days(last, -1)), 0)
		self.assertGreaterEqual(reports.take_snapshot(self.company, last), 1)
		self.assertEqual(reports.take_snapshot(self.company, last), 0)
		snap = frappe.get_all(reports.SNAPSHOT, filters={"building": self.unit.building, "month_end": last}, fields=["units", "occupied", "rate"])
		self.assertEqual((snap[0].units, snap[0].occupied, flt(snap[0].rate)), (1, 1, 100.0))

	def test_the_report_shows_today_and_the_kept_months(self):
		self.monthly()
		reports.take_snapshot(self.company, getdate(get_last_day(today())))
		data = self.rows("occupancy_rate")
		self.assertEqual(data[0]["period"], "Today, all buildings")
		self.assertTrue(any(r["period"].startswith("Month end") for r in data))


class TestWhoMayOpenThem(ReportBase):
	def test_the_staff_may_and_a_resident_may_not(self):
		from estate_ops.estate_ops.report.rent_roll.rent_roll import execute
		from estate_ops.utils.role_users import make_user

		frappe.set_user(make_user("Estate Office"))
		execute({"company": self.company})
		frappe.set_user(make_user("Resident"))
		with self.assertRaises(frappe.PermissionError):
			execute({"company": self.company})
