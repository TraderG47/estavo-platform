"""The next fiscal year exists on every site, so the 1 January billing run can post (go-live rehearsal, 31 Dec 2026)."""
import datetime as dt
import frappe
from frappe.tests import IntegrationTestCase

from estate_ops.utils import fiscal


class TestFiscalYears(IntegrationTestCase):
	def setUp(self):
		self.addCleanup(frappe.db.rollback)

	def test_this_year_and_the_next_are_made_once_and_never_twice(self):
		this = dt.date.today().year
		for y in (this, this + 1):
			frappe.db.delete("Fiscal Year", {"name": str(y)})
		made = fiscal.ensure()
		self.assertEqual(sorted(made), [str(this), str(this + 1)])
		self.assertEqual(fiscal.ensure(), [])
		row = frappe.db.get_value("Fiscal Year", str(this + 1), ["year_start_date", "year_end_date"], as_dict=True)
		self.assertEqual((str(row.year_start_date), str(row.year_end_date)), (f"{this + 1}-01-01", f"{this + 1}-12-31"))

	def test_the_year_after_the_next_appears_when_the_next_becomes_this_one(self):
		later = dt.date(dt.date.today().year + 1, 6, 1)
		made = fiscal.ensure(today=later)
		self.assertIn(str(later.year + 1), made)

	def test_it_is_a_daily_job_and_runs_after_migrate(self):
		from estate_ops import hooks

		self.assertIn("estate_ops.utils.fiscal.ensure", hooks.after_migrate)
		self.assertIn("estate_ops.utils.fiscal.ensure", hooks.scheduler_events["daily"])
