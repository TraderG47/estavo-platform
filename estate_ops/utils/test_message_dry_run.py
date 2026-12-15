"""The Message dry run: lists who would get what, sends nothing, changes nothing, and matches what the job really sends."""

from unittest.mock import patch

import frappe
from frappe.utils import today

from estate_ops.portal import escalation
from estate_ops.utils import message_dry_run
from estate_ops.utils.estate_test_fixtures import set_estate_setting
from estate_ops.whatsapp import notify
from estate_ops.whatsapp.test_messaging import MessagingBase, run_now
from estate_ops.whatsapp.test_notification_rules import TMPL

JOB = "estate_ops.portal.escalation.notify_owners_of_suspensions"
LABEL = "Owner notices for suspended units"


def messy_job():
	"""Commits and rolls back inside, as some jobs do."""
	unit = frappe.flags.dry_run_test_unit
	frappe.db.set_value("Unit", unit, "suspension_notified_on", today())
	frappe.db.commit()
	frappe.db.rollback()
	frappe.db.set_value("Unit", unit, "suspension_notified_on", today())
	frappe.db.commit()


def calls_out():
	import requests

	requests.get("https://example.invalid/")


class TestMessageDryRun(MessagingBase):
	def setUp(self):
		super().setUp()
		set_estate_setting(self, self.company, notifications_enabled=0, escalate_suspended_to_owner=1, owner_escalation_template="esc")
		frappe.db.set_value("Customer", self.customer.name, "estate_status_override", "Force Suspended")

	def snapshot(self):
		return {
			"log": frappe.db.count("Estate Notification Log"),
			"mail": frappe.db.count("Email Queue"),
			"marker": frappe.db.get_value("Unit", self.unit.name, "suspension_notified_on"),
			"marker_all": frappe.db.count("Unit", {"suspension_notified_on": ["is", "set"]}),
			"switch": frappe.db.get_value("Estate Settings", self.company, "notifications_enabled"),
			"units": frappe.db.count("Unit"),
		}

	def dry_run(self, **kwargs):
		with patch(TMPL) as tmpl, patch.object(frappe, "sendmail") as mail:
			rows = [r for r in message_dry_run.run(**kwargs) if r["job"] == LABEL]
		return rows, tmpl, mail

	def test_it_lists_the_recipient_and_sends_nothing(self):
		rows, tmpl, mail = self.dry_run()
		tmpl.assert_not_called()
		mail.assert_not_called()
		would = [r for r in rows if r["status"] == "Would send"]
		self.assertTrue(would, rows)
		self.assertIn(self.landlord.first_name, " ".join(r["recipient"] for r in would))

	def test_it_changes_nothing_even_with_the_switch_off_and_a_marker_the_job_would_set(self):
		before = self.snapshot()
		self.dry_run()
		self.assertEqual(self.snapshot(), before)
		self.assertEqual(before["switch"], 0)
		self.assertFalse(before["marker"])

	def test_the_list_equals_what_the_job_really_sends(self):
		rows, _tmpl, _mail = self.dry_run()
		listed = {message_dry_run._digits(r["address"])[-10:] if r["channel"] == "WhatsApp" else r["address"] for r in rows if r["status"] == "Would send"}
		set_estate_setting(self, self.company, notifications_enabled=1)
		with patch.object(frappe, "enqueue", side_effect=run_now), patch(TMPL) as tmpl, patch.object(frappe, "sendmail") as mail, patch.object(frappe.db, "commit"):
			escalation.notify_owners_of_suspensions()
		sent = {message_dry_run._digits(c.args[0])[-10:] for c in tmpl.call_args_list}
		sent |= {r for c in mail.call_args_list for r in (c.kwargs.get("recipients") or [])}
		self.assertTrue(sent, "the real run sent nothing, so this test proves nothing")
		self.assertEqual(listed, sent)

	def test_a_real_recipient_is_flagged_and_a_demo_one_is_not(self):
		rows, _t, _m = self.dry_run()
		self.assertTrue(message_dry_run.real_recipients(rows))
		frappe.db.set_value("Contact", self.landlord.name, "first_name", "DEMO Landlord")
		rows, _t, _m = self.dry_run()
		self.assertFalse(message_dry_run.real_recipients(rows))
		self.assertTrue([r for r in message_dry_run.run(demo_only=True) if r["job"] == LABEL and r["status"] == "Would send"])

	def test_a_job_that_commits_or_rolls_back_inside_still_changes_nothing(self):
		before = self.snapshot()
		frappe.flags.dry_run_test_unit = self.unit.name
		self.addCleanup(setattr, frappe.flags, "dry_run_test_unit", None)
		with patch.object(message_dry_run, "JOBS", (("messy job", f"{__name__}.messy_job", None),)):
			rows = message_dry_run.run()
		self.assertEqual(rows[0]["status"], "No messages today")
		self.assertEqual(self.snapshot(), before)

	def test_a_network_call_is_blocked_and_reported_not_made(self):
		rows = message_dry_run.run_job(f"{__name__}.calls_out", "network job")
		self.assertEqual(rows[-1]["status"], "Job stopped with an error")
		self.assertIn("blocked", rows[-1]["message"])

	def test_monthly_jobs_are_only_run_when_asked(self):
		self.assertTrue([r for r in message_dry_run.run() if r["job"] == "Monthly statements" and r["status"].startswith("Not run")])

	def test_the_report_is_for_system_manager_and_estate_manager_only(self):
		report = frappe.get_doc("Report", "Message dry run")
		self.assertEqual({r.role for r in report.roles}, {"System Manager", "Estate Manager"})
		self.assertEqual(report.report_type, "Script Report")
