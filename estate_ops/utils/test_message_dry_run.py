"""The Message dry run: lists who would get what, sends nothing, changes nothing, and matches what the job really sends."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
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


def _quietly(fn):
	try:
		fn()
	except Exception:
		pass  # a job that swallows its errors: the report must still show what was blocked


def _probe():
	frappe.get_doc({"doctype": "ToDo", "description": "dry run probe"}).insert(ignore_permissions=True)


def tries_to_commit():
	_probe()
	frappe.db.commit()
	_quietly(lambda: frappe.db.sql("commit"))
	_quietly(lambda: frappe.db.sql("create table dry_run_probe (x int)"))


def tries_to_queue():
	from frappe.utils.background_jobs import enqueue

	enqueue("frappe.ping")
	enqueue("frappe.ping", enqueue_after_commit=True)
	frappe.db.commit()


def tries_the_network():
	import socket

	_quietly(lambda: socket.create_connection(("192.0.2.1", 443), timeout=1))


def tries_files():
	import subprocess

	path = frappe.get_site_path("public", "files", "dry-run-probe.txt")
	_quietly(lambda: open(path, "w").write("x"))
	_quietly(lambda: subprocess.run(["true"]))


def tries_redis_and_error_log():
	frappe.cache.set_value("dry_run_probe", 1)
	frappe.log_error(title="dry run probe")


def tries_retention():
	from estate_ops.access import code_retention

	_quietly(code_retention.purge)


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

	def test_every_scheduled_job_is_either_listed_or_excluded_on_purpose(self):
		from estate_ops import hooks

		scheduled = set()
		for value in hooks.scheduler_events.values():
			for paths in (value.values() if isinstance(value, dict) else [value]):
				scheduled |= set(paths)
		listed = {path for _label, path, _day in message_dry_run.JOBS}
		# a job hooks.py schedules on a document class is excluded by name too
		missing = {p for p in scheduled - listed - set(message_dry_run.EXCLUDED) if "estate_payment_gateway" not in p}
		self.assertEqual(missing, set())
		self.assertFalse(listed & set(message_dry_run.EXCLUDED))
		for path in ("estate_ops.access.code_retention.purge", "estate_ops.access.guard_admin.purge"):
			self.assertIn(path, message_dry_run.EXCLUDED)

	def test_the_report_is_for_the_system_manager_and_the_estate_manager_and_president(self):
		report = frappe.get_doc("Report", "Message dry run")
		self.assertEqual({r.role for r in report.roles}, {"System Manager", "Estate Administrator", "Estate President"})
		self.assertEqual(report.report_type, "Script Report")


class TestMessageDryRunProcess(IntegrationTestCase):
	"""The sealed process, as the report starts it. It has its own connection, so this class holds no uncommitted rows."""

	def setUp(self):
		frappe.db.commit()

	def test_in_its_own_process_nothing_gets_out_or_stays(self):
		"""Each job below tries one way out. The process sees committed data only, so the checks are on committed state."""
		path = frappe.get_site_path("public", "files", "dry-run-probe.txt")
		jobs = [(name, f"{__name__}.{name}", None) for name in ("tries_to_commit", "tries_to_queue", "tries_the_network", "tries_files", "tries_redis_and_error_log", "tries_retention")]
		errors = frappe.db.count("Error Log")
		frappe.cache.delete_value("dry_run_probe")
		rows = message_dry_run.run_isolated(jobs=jobs)
		by_job = {}
		for row in rows:
			by_job.setdefault(row["job"], []).append(f"{row['status']}: {row['message']}")
		text = str(by_job)
		frappe.db.rollback()  # a fresh look at what is committed
		self.assertFalse(frappe.db.exists("ToDo", {"description": "dry run probe"}), text)
		self.assertIn("database statement: commit", " ".join(by_job["tries_to_commit"]))
		self.assertIn("database statement: create", " ".join(by_job["tries_to_commit"]))
		self.assertIn("background job not queued", " ".join(by_job["tries_to_queue"]))
		self.assertIn("network connection", " ".join(by_job["tries_the_network"]))
		self.assertIn("file write", " ".join(by_job["tries_files"]))
		self.assertIn("starting a program", " ".join(by_job["tries_files"]))
		self.assertIsNone(frappe.cache.get_value("dry_run_probe", use_local_cache=False))
		self.assertEqual(frappe.db.count("Error Log"), errors)
		self.assertIn("retention/archive", " ".join(by_job["tries_retention"]))
		import os

		self.assertFalse(os.path.exists(path))
