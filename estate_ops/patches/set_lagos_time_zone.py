"""One-off: move a site from the wrong system time zone (Asia/Kolkata was set
at site creation) to Africa/Lagos, and re-express the timestamps this app
stores so they still denote the same instants.

Frappe stores naive datetimes in the *system* time zone, so merely flipping
the setting would silently shift every stored time by the difference (4h30
for Kolkata -> Lagos): active Access Codes would live 4.5h longer, and
Scheduled Job Type.last_execution would sit 4.5h "in the future", stalling the
scheduler's hourly/daily/cron jobs until the clock caught up. So the setting
and the app's own datetime columns are converted together, once.

Framework bookkeeping columns (creation/modified of unrelated documents) are
left alone: they are display-only.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

import frappe

TARGET = "Africa/Lagos"

# (table, column) pairs holding wall-clock datetimes written by estate_ops
# or read against now_datetime() by the scheduler.
COLUMNS = [
	("tabAccess Code", "valid_from"),
	("tabAccess Code", "valid_to"),
	("tabAccess Code", "creation"),  # history windows are cut on creation time
	("tabAccess Code", "modified"),
	("tabAccess Code Use", "used_on"),
	("tabAccess Code Use", "creation"),
	("tabAccess Code Use", "modified"),
	("tabUnit Occupant", "whatsapp_verified_on"),
	("tabUnit Occupant", "verification_prompt_sent_on"),
	("tabUnit Occupant", "authorised_on"),
	("tabUnit Occupant", "special_codes_granted_on"),
	("tabScheduled Job Type", "last_execution"),
]


def execute():
	settings = frappe.get_doc("System Settings")
	old = settings.time_zone or TARGET
	if old != TARGET:
		_convert(ZoneInfo(old), ZoneInfo(TARGET))
		settings.time_zone = TARGET
		settings.save(ignore_permissions=True)
	_ensure_nigeria_defaults(settings)
	frappe.clear_cache()


def _convert(src: ZoneInfo, dst: ZoneInfo):
	for table, column in COLUMNS:
		if not frappe.db.table_exists(table.removeprefix("tab")):
			continue
		rows = frappe.db.sql(
			f"select name, `{column}` from `{table}` where `{column}` is not null", as_list=True
		)
		for name, value in rows:
			if not isinstance(value, datetime):
				continue
			converted = value.replace(tzinfo=src).astimezone(dst).replace(tzinfo=None)
			frappe.db.sql(f"update `{table}` set `{column}`=%s where name=%s", (converted, name))


def _ensure_nigeria_defaults(settings):
	settings.reload()
	changed = False
	for field, value in (("country", "Nigeria"), ("date_format", "dd-mm-yyyy")):
		if settings.get(field) != value:
			settings.set(field, value)
			changed = True
	if changed:
		settings.save(ignore_permissions=True)
