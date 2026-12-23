"""Counting the units a client is billed on (licence wallet spec 2a): the rule, the month's count on the 1st and its peak, the one-time
notice when the licence is first exceeded, the console flag after 2 months, and the report to estavo-hooks."""

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops import roles
from estate_ops.licensing import api, core, units
from estate_ops.test_roles import make_user
from estate_ops.utils.estate_test_fixtures import make_company, make_unit

COMPANY = "Licence Units Test Co"


def flow_terms(licensed, **over):
	return {**core.default_terms("flow"), "licensed_units": licensed, **over}


class UnitsBase(IntegrationTestCase):
	def setUp(self):
		self.company = make_company(COMPANY)
		frappe.db.delete(units.DT)
		self.base = units.count_units()
		self.terms = flow_terms(self.base + 5)
		patcher = patch.object(units, "terms", side_effect=lambda: ("flow", self.terms))
		patcher.start()
		self.addCleanup(patcher.stop)
		self.addCleanup(setattr, frappe.flags, "in_units_job", None)

	def occupied_unit(self):
		unit = make_unit(self.company)
		frappe.db.set_value("Unit", unit.name, "status", "Occupied")
		return unit

	def row(self, period=None):
		return frappe.get_doc(units.DT, {"period": period or units.period_of()})


class TestCounting(UnitsBase):
	def test_the_rule_decides_what_counts(self):
		before_all, before_occupied = units.count_units("all_declared"), units.count_units("occupied_with_floor")
		self.occupied_unit()
		make_unit(self.company)  # declared, not occupied
		self.assertEqual(units.count_units("occupied_with_floor"), before_occupied + 1)
		self.assertEqual(units.count_units("all_declared"), before_all + 2)

	def test_the_first_record_sets_the_count_on_the_1st_and_the_peak(self):
		out = units.record()
		row = self.row()
		self.assertEqual((out["count"], row.count_on_first, row.peak, row.licensed_units), (self.base, self.base, self.base, self.base + 5))

	def test_the_peak_rises_with_new_units_and_never_falls(self):
		units.record()
		first = self.row().count_on_first
		u1, u2 = self.occupied_unit(), self.occupied_unit()
		units.record()
		self.assertEqual((self.row().peak, self.row().count_on_first), (first + 2, first))
		frappe.db.set_value("Unit", u1.name, "status", "Vacant")
		frappe.db.set_value("Unit", u2.name, "status", "Vacant")
		units.record()
		self.assertEqual((self.row().peak, self.row().count_on_first), (first + 2, first))  # moving out does not lower the peak

	def test_adding_a_unit_updates_the_peak_by_itself(self):
		"""The hook is registered for a new unit and for any change (frappe.get_hooks is cached per bench, so read the module), and
		running it raises the peak."""
		events = frappe.get_module("estate_ops.hooks").doc_events["Unit"]
		self.assertEqual(events["after_insert"], "estate_ops.licensing.units.on_unit_change")
		self.assertEqual(events["on_update"], "estate_ops.licensing.units.on_unit_change")
		units.record()
		unit = make_unit(self.company)
		frappe.db.set_value("Unit", unit.name, "status", "Occupied")
		units.on_unit_change(frappe.get_doc("Unit", unit.name))
		self.assertEqual(self.row().peak, self.base + 1)

	def test_a_change_of_the_licensed_number_is_followed(self):
		units.record()
		self.terms = flow_terms(self.base + 9)
		units.record()
		self.assertEqual(self.row().licensed_units, self.base + 9)

	def test_without_a_licence_with_terms_nothing_is_counted(self):
		with patch.object(units, "terms", return_value=(None, None)):
			self.assertIsNone(units.record())
		self.assertEqual(frappe.db.count(units.DT), 0)

	def test_a_failing_count_never_breaks_saving_a_unit(self):
		with patch.object(units, "record", side_effect=RuntimeError("boom")):
			units.on_unit_change(None)  # no exception

	def test_installing_and_migrating_do_not_count(self):
		self.addCleanup(setattr, frappe.flags, "in_migrate", frappe.flags.in_migrate)
		frappe.flags.in_migrate = True
		with patch.object(units, "record") as rec:
			units.on_unit_change(None)
		rec.assert_not_called()

	def test_the_rows_are_not_edited_by_hand(self):
		units.record()
		row = self.row()
		row.peak = 1
		frappe.flags.in_units_job = None
		with self.assertRaises(frappe.ValidationError):
			row.save()


class TestTheNotice(UnitsBase):
	def setUp(self):
		super().setUp()
		self.president = make_user([roles.PRESIDENT])
		self.finance = make_user([roles.FINANCE_OFFICE]) if hasattr(roles, "FINANCE_OFFICE") else make_user(["Finance Office"])
		self.terms = flow_terms(self.base)  # one more unit goes over

	def test_the_client_is_told_once_when_the_units_first_exceed_the_licence(self):
		with patch("frappe.sendmail") as mail:
			units.record()
			mail.assert_not_called()  # at the licensed number: nothing to say
			self.occupied_unit()
			units.record()
			self.occupied_unit()
			units.record()  # still above: not told again
		mail.assert_called_once()
		sent = mail.call_args.kwargs
		self.assertIn(self.president, sent["recipients"])
		self.assertIn(self.finance, sent["recipients"])
		self.assertIn(f"You now have {self.base + 1} units", sent["message"])
		self.assertIn("No unit is ever refused", sent["message"])
		self.assertEqual(self.row().notified_on, frappe.utils.getdate())
		log = frappe.get_all("Master Action Log", filters={"action": "Licensed units exceeded"}, fields=["target"], limit=1)
		self.assertEqual(log[0].target, str(self.base + 1))  # the Master hears too

	def test_the_notice_is_not_repeated_in_a_later_month(self):
		with patch("frappe.sendmail") as mail:
			self.occupied_unit()
			units.record(day="2027-03-10")
			units.record(day="2027-04-10")
		mail.assert_called_once()

	def test_no_notice_while_notices_are_stopped_but_it_is_logged(self):
		with patch("frappe.sendmail") as mail, patch("estate_ops.licensing.enforce.notices_stopped", return_value=True):
			self.occupied_unit()
			units.record()
		mail.assert_not_called()
		self.assertTrue(frappe.db.exists("Master Action Log", {"action": "Licensed units exceeded"}))


class TestTwoMonthsAbove(UnitsBase):
	def add(self, period, peak, licensed):
		frappe.get_doc({"doctype": units.DT, "period": period, "count_on_first": peak, "peak": peak, "licensed_units": licensed}).insert(ignore_permissions=True)

	def test_the_flag_counts_consecutive_months_up_to_the_latest(self):
		self.add("2027-01", 25, 20)
		self.add("2027-02", 19, 20)  # back under the licence: the run restarts
		self.add("2027-03", 22, 20)
		self.assertEqual(units.above_licence_months(), 1)
		self.add("2027-04", 23, 20)
		self.assertEqual(units.above_licence_months(), 2)  # the console flags the client at 2
		self.add("2027-05", 20, 20)  # at the licence is not above it
		self.assertEqual(units.above_licence_months(), 0)


class TestReporting(UnitsBase):
	def test_the_report_is_what_hooks_needs(self):
		units.record()
		self.occupied_unit()
		units.record()
		data = units.report()
		self.assertEqual(data, {"period": units.period_of(), "count_on_first": self.base, "peak": self.base + 1, "licensed_units": self.base + 5,
		                        "above_licence_months": 0})
		self.assertIsNone(units.report("2020-01"))

	def test_it_is_sent_to_hooks_and_marked(self):
		units.record()
		with patch("estate_ops.payments.hooks_client.call") as call:
			sent = units.send_report()
		call.assert_called_once_with("POST", "/v1/units", sent)
		self.assertIsNotNone(self.row().reported_on)

	def test_a_hooks_that_is_down_is_tried_again_next_time(self):
		from estate_ops.payments import hooks_client

		units.record()
		with patch("estate_ops.payments.hooks_client.call", side_effect=hooks_client.HooksError("down")):
			self.assertIsNone(units.send_report())
		self.assertIsNone(self.row().reported_on)

	def test_the_daily_job_counts_and_reports(self):
		with patch("estate_ops.payments.hooks_client.call") as call:
			units.daily()
		call.assert_called_once()
		self.assertEqual(call.call_args.args[:2], ("POST", "/v1/units"))
		with patch.object(units, "terms", return_value=(None, None)), patch("estate_ops.payments.hooks_client.call") as call:
			units.daily()  # no licence terms: nothing to report
		call.assert_not_called()
