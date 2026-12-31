"""Message dry run: for each scheduled job that can send a message, who would receive what if it ran now.

It runs the real job code, so the answer is what the job would do, in a separate short-lived process that is sealed first
(utils/dry_run_seal.py: no commit, no queue, no network, no file or Redis writes), inside one database transaction that is
always rolled back:
  * nothing is committed (frappe.db.commit does nothing; frappe.db.rollback goes back to the start of the job);
  * WhatsApp and email calls are recorded instead of made (the client functions, frappe.sendmail), and any other network
    call stops the job with an error;
  * background jobs are recorded, except message tasks (notify.run_queued), which are run on the spot so their recipients
    are listed;
  * the estate's master switch is treated as ON, whatever it is today, because the question is who would be reached when
    it is on (the switch value is put back with the rollback).
Nothing is sent and nothing is changed."""

import json
import os
import re
import subprocess
import sys
from contextlib import ExitStack
from unittest.mock import patch

import frappe
from frappe.utils import now_datetime

from estate_ops.utils import dry_run_seal
from estate_ops.whatsapp import client, notify

# (label, dotted path, runs only on day N of the month or None). "Monthly" ones are left out unless asked for.
JOBS = (
	("Owner notices for suspended units", "estate_ops.portal.escalation.notify_owners_of_suspensions", None),
	("Invoice payment reminders", "estate_ops.whatsapp.notify.send_payment_reminders", None),
	("Pre-due and overdue account reminders", "estate_ops.billing.reminders.run_daily", None),
	("Pre-suspension warnings", "estate_ops.billing.presuspension.run_daily", None),
	("Suspension recovery (services restored)", "estate_ops.billing.suspension.run_daily_recovery", None),
	("Landlord move-out reminders", "estate_ops.portal.moveout.remind_landlords", None),
	("Refund reminders", "estate_ops.billing.transfers.remind_refunds", None),
	("Gate: daily admin checks", "estate_ops.access.guard_admin.run_daily", None),
	("Gate: end-of-day summary", "estate_ops.access.guard_admin.send_daily_summary", None),
	("LAWMA reminders and lists", "estate_ops.billing.lawma.run_daily", None),
	("Rent invoices (renter e-mails)", "estate_ops.rentals.invoicing.daily", None),
	("Accountant's daily payments report", "estate_ops.payments.jobs.daily_report", None),
	("Failed-send digest to System Managers", "estate_ops.whatsapp.delivery.send_failure_digest", None),
	("Number-confirmation timeouts", "estate_ops.whatsapp.verification.check_verification_timeouts", None),
	("Check-in notice retries", "estate_ops.access.checkin_notice.retry_failed", None),
	("Access holds lifted after payment", "estate_ops.access.hold.restore_paid", None),
	("Announcements due to be sent", "estate_ops.announcements.service.process_due", None),
	("Announcement reminders", "estate_ops.announcements.service.send_due_reminders", None),
	("Monthly statements", "estate_ops.whatsapp.notify.send_monthly_statements", 1),
	("Monthly suspension check", "estate_ops.billing.suspension.run_monthly_check", 1),
	("Monthly invoice run", "estate_ops.billing.monthly.run_for_enabled_estates", 1),
)

# Every other scheduled job, and why it is not run. The retention jobs delete records and write to R2: they are never run here.
EXCLUDED = {
	"estate_ops.utils.fiscal.ensure": "makes the next fiscal year, sends nothing",
	"estate_ops.announcements.service.archive_old": "retention: deletes bodies, attachments and recipient rows",
	"estate_ops.access.code_retention.purge": "retention: archives to R2 and deletes",
	"estate_ops.access.guard_admin.purge": "retention: archives to R2 and deletes",
	"estate_ops.retention.jobs.flag_retention_due": "retention: flags records, sends nothing",
	"estate_ops.portal.link_log.purge_old_traces": "deletes old traces, sends nothing",
	"estate_ops.auditor.setup.disable_expired": "disables expired auditors, sends nothing",
	"estate_ops.portal.issues.close_resolved_issues": "closes issues; its message goes through a document event listed in the notes",
	"estate_ops.access.guard_keys.expire_due": "expires keys, sends nothing",
	"estate_ops.whatsapp.template_api.sync_statuses": "asks Meta for template status",
	"estate_ops.portal.moveout.apply_due": "applies move-outs",
	"estate_ops.access.service.expire_codes": "expires codes, sends nothing",
	"estate_ops.netavo.service.daily": "calls NETAVO, so it cannot be dry-run (the network is sealed); its only messages are the resident notices internet_paused and internet_restored (netavo/notices.py send_pending), e-mail to the Primary Resident and Deputy, held while notifications are off",
	"estate_ops.rentals.leases.daily": "moves leases to Expiring or Expired, sends nothing (renter notices come with R3)",
	"estate_ops.rentals.applications.daily": "retries NIN checks, expires invitations, deletes rejected applications after 90 days; sends nothing",
	"estate_ops.payments.jobs.scheduled_reconcile": "verifies open sessions through estavo-hooks",
	"estate_ops.payments.jobs.retry_unposted": "posts payments",
	"estate_ops.utils.redact.scrub_sent_email": "rewrites sent mail",
	"estate_ops.licensing.credit.hourly": "reads the prepaid subscription credit from estavo-hooks; its only message is one request a month to the client's staff to top it up",
	"estate_ops.licensing.units.daily": "counts units and reports them to estavo-hooks; its only message is one notice to the client's staff, the first time the licence is exceeded",
	"estate_ops.licensing.jobs.daily": "licence warnings to staff and the platform; records them in site_config, which a dry run cannot undo",
}

SAVEPOINT = "message_dry_run_job"
RESULT = "@@DRY-RUN-ROWS@@"


class NetworkBlocked(Exception):
	pass


def _digits(value) -> str:
	return re.sub(r"\D", "", value or "")


def _contact_for_number(number: str):
	tail = _digits(number)[-10:]
	if not tail:
		return None
	row = frappe.db.sql(
		"select name, concat_ws(' ', first_name, last_name) from `tabContact` where right(regexp_replace(ifnull(mobile_no, ''), '[^0-9]', ''), 10) = %s limit 1",
		tail,
	)
	return row[0] if row else None


def _contact_for_email(email: str):
	row = frappe.db.sql(
		"select c.name, concat_ws(' ', c.first_name, c.last_name) from `tabContact` c join `tabContact Email` e on e.parent = c.name where e.email_id = %s limit 1",
		email,
	)
	if row:
		return row[0]
	name = frappe.db.get_value("User", email, "full_name")
	return (None, name) if name else None


def is_demo(name: str | None) -> bool:
	return (name or "").strip().upper().startswith("DEMO")


class Recorder:
	def __init__(self):
		self.out = []  # captured deliveries
		self.queued = []
		self.counter = 0

	def whatsapp(self, kind):
		def fake(to, *args, **kwargs):
			self.counter += 1
			template = args[0] if kind == "template" and args else None
			self.out.append({"channel": "WhatsApp", "to": to, "message": template or kind})
			return {"messages": [{"id": f"dry-run-{self.counter}"}]}

		return fake

	def sendmail(self, *args, **kwargs):
		recipients = kwargs.get("recipients") or (args[0] if args else [])
		if isinstance(recipients, str):
			recipients = [recipients]
		for to in recipients or []:
			self.out.append({"channel": "Email", "to": to, "message": kwargs.get("subject") or ""})

	def enqueue(self, method, *args, **kwargs):
		if isinstance(method, str) and method.endswith("notify.run_queued"):
			return notify.run_queued(kwargs["task"], kwargs["bulk_run"], kwargs["payload"])
		self.queued.append(str(method))


def _no_network(*args, **kwargs):
	raise NetworkBlocked("a network call was made; blocked in a dry run")


def run_job(job: str, label: str) -> list:
	"""Runs one job inside the dry-run guard and returns its rows (see `columns`). The caller rolls back."""
	rec = Recorder()
	seen = len(dry_run_seal.blocked)
	started = now_datetime()  # the clock that stamps `creation` (the database server's own clock can be in another zone)
	frappe.db.savepoint(SAVEPOINT)
	error = None
	try:
		with ExitStack() as stack:
			for name in ("send_text_message", "send_link_message", "send_interactive_buttons", "send_image", "send_document_message", "send_pdf"):
				stack.enter_context(patch.object(client, name, rec.whatsapp(name)))
			stack.enter_context(patch.object(client, "send_template_message", rec.whatsapp("template")))
			stack.enter_context(patch.object(client, "upload_media", lambda *a, **k: "dry-run-media"))
			stack.enter_context(patch.object(client, "upload_image", lambda *a, **k: "dry-run-media"))
			stack.enter_context(patch.object(frappe, "sendmail", rec.sendmail))
			stack.enter_context(patch.object(frappe, "enqueue", rec.enqueue))
			stack.enter_context(patch.object(frappe.db, "commit", lambda *a, **k: None))
			real_rollback = frappe.db.rollback
			stack.enter_context(patch.object(frappe.db, "rollback", lambda *a, save_point=None, **k: real_rollback(save_point=save_point or SAVEPOINT)))
			stack.enter_context(patch("requests.sessions.Session.request", _no_network))
			for name in ("invoice_pdf_bytes", "receipt_pdf_bytes", "statement_pdf_bytes"):  # attachments are not needed to list recipients
				stack.enter_context(patch(f"estate_ops.portal.documents.{name}", lambda *a, **k: b""))
			frappe.get_attr(job)()
	except Exception as exc:
		error = f"{type(exc).__name__}: {exc}"[:300]
	logs = frappe.get_all(
		"Estate Notification Log", filters={"creation": [">=", started], "status": ["in", ["Skipped", "Failed"]]},
		fields=["template_key", "status", "channel", "detail", "contact"], order_by="creation",
	)
	rows = []
	for item in rec.out:
		who = _contact_for_number(item["to"]) if item["channel"] == "WhatsApp" else _contact_for_email(item["to"])
		name = who[1] if who else None
		rows.append({"job": label, "status": "Would send", "channel": item["channel"], "message": item["message"], "recipient": name or "(no contact found)", "address": item["to"], "demo": 1 if is_demo(name) else 0})
	for log in logs:
		name = frappe.db.get_value("Contact", log.contact, ["first_name", "last_name"]) if log.contact and frappe.db.exists("Contact", log.contact) else None
		name = " ".join(x for x in (name or ()) if x) or log.contact or ""
		rows.append({"job": label, "status": f"Not sent ({log.status.lower()})", "channel": log.channel or "", "message": log.template_key, "recipient": name, "address": log.detail or "", "demo": 1 if is_demo(name) else 0})
	for method in rec.queued:
		rows.append({"job": label, "status": "Background task not run", "channel": "", "message": method, "recipient": "", "address": "", "demo": 0})
	for what in sorted(set(dry_run_seal.blocked[seen:])):
		rows.append({"job": label, "status": "Blocked in the dry run", "channel": "", "message": what, "recipient": "", "address": "", "demo": 0})
	if error:
		rows.append({"job": label, "status": "Job stopped with an error", "channel": "", "message": error, "recipient": "", "address": "", "demo": 0})
	elif not rows:
		rows.append({"job": label, "status": "No messages today", "channel": "", "message": "", "recipient": "", "address": "", "demo": 0})
	return rows


def run(include_monthly=False, demo_only=False, job=None) -> list:
	"""All rows, for all jobs (or the one named). Always leaves the database as it found it."""
	rows = []
	user = frappe.session.user
	frappe.set_user("Administrator")
	frappe.db.savepoint("message_dry_run_all")
	try:
		frappe.db.sql("update `tabEstate Settings` set notifications_enabled = 1")  # rolled back below
		for label, path, day in JOBS:
			if job and job not in (label, path):
				continue
			if day and not include_monthly:
				rows.append({"job": label, "status": f"Not run (monthly, runs on day {day}); tick 'Include monthly jobs'", "channel": "", "message": "", "recipient": "", "address": "", "demo": 0})
				continue
			rows += run_job(path, label)
	finally:
		frappe.db.rollback(save_point="message_dry_run_all")
		frappe.set_user(user)
	if demo_only:
		rows = [r for r in rows if r["demo"] or r["status"] in ("No messages today", "Job stopped with an error") or r["status"].startswith("Not run")]
	return rows


def real_recipients(rows) -> list:
	"""The rows a go-live gate cares about: a message that would go out to someone who is not a DEMO person."""
	return [r for r in rows if r["status"] == "Would send" and not r["demo"]]


def run_isolated(include_monthly=False, demo_only=False, jobs=None, timeout=100) -> list:
	"""run() in its own sealed process: what the report calls. `jobs` is for tests."""
	options = json.dumps({"include_monthly": include_monthly, "demo_only": demo_only, "jobs": jobs})
	done = subprocess.run(
		[sys.executable, "-m", "estate_ops.utils.message_dry_run", frappe.local.site, options],
		cwd=os.path.abspath(frappe.local.sites_path), capture_output=True, text=True, timeout=timeout,
	)
	for line in done.stdout.splitlines():
		if line.startswith(RESULT):
			return json.loads(line[len(RESULT):])
	frappe.throw(f"The dry run did not finish. Nothing was sent or changed. {done.stderr.strip()[-600:]}")


def main(site: str, options: str):
	global JOBS
	options = json.loads(options)
	frappe.init(site=site, sites_path=".")
	frappe.connect()
	try:
		if options.get("jobs"):
			JOBS = tuple(tuple(j) for j in options["jobs"])
		for _label, path, _day in JOBS:
			frappe.get_attr(path)  # import everything before the seal
		dry_run_seal.seal()
		rows = run(include_monthly=options.get("include_monthly"), demo_only=options.get("demo_only"))
		print(RESULT + json.dumps(rows, default=str), flush=True)
	finally:
		frappe.destroy()


if __name__ == "__main__":
	# run as a module: use the importable copy, so that the jobs and this file share one set of names
	from estate_ops.utils import message_dry_run

	message_dry_run.main(*sys.argv[1:3])
