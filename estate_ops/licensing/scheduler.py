"""Scheduled jobs on hold (spec 9.2): invoices keep being raised silently and payments keep being recorded; every
other ESTAVO job returns at once. Frappe's and ERPNext's own jobs keep running, with e-mail muted."""

import frappe
from frappe.core.doctype.scheduled_job_type.scheduled_job_type import ScheduledJobType
from frappe.utils import now_datetime

from estate_ops.licensing import api

RUN_ON_HOLD = frozenset({
	"estate_ops.billing.monthly.run_for_enabled_estates",   # invoices, silently
	"estate_ops.payments.jobs.retry_unposted",              # payments already received are posted
	"estate_ops.payments.jobs.scheduled_reconcile",
	"estate_ops.access.guard_keys.expire_due",              # gate shifts still end on time
	"estate_ops.utils.redact.scrub_sent_email",             # housekeeping, sends nothing
	"estate_ops.licensing.jobs.daily",
})


def skipped_on_hold(method: str) -> bool:
	return method.startswith("estate_ops.") and method not in RUN_ON_HOLD and api.state().on_hold


class LicensedScheduledJobType(ScheduledJobType):
	def execute(self):
		if self.method and skipped_on_hold(self.method):
			# not run and not logged as run; the next one is due at its usual time
			self.db_set("last_execution", now_datetime(), update_modified=False)
			frappe.db.commit()
			return
		return super().execute()
