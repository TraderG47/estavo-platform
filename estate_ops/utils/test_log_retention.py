"""Retention of our own logs is governed by Log Settings (rows either side of the limit)."""

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from estate_ops.estate_ops.doctype.estate_notification_log.estate_notification_log import EstateNotificationLog
from estate_ops.estate_ops.doctype.whatsapp_message_log.whatsapp_message_log import WhatsAppMessageLog

DAYS = {"WhatsApp Status Event": 60, "WhatsApp Message Log": 90, "Estate Notification Log": 365, "Gateway Event": 365}


class TestLogRetention(IntegrationTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_every_log_is_listed_with_its_days_and_can_be_cleared(self):
		defaults = frappe.get_hooks("default_log_clearing_doctypes", app_name="estate_ops")
		rows = {r.ref_doctype: r.days for r in frappe.get_doc("Log Settings").logs_to_clear}
		for doctype, days in DAYS.items():
			self.assertEqual(defaults[doctype], [days])
			self.assertEqual(rows.get(doctype), days, doctype)
			controller = frappe.get_doc({"doctype": doctype}).__class__
			self.assertTrue(callable(getattr(controller, "clear_old_logs", None)), doctype)

	def test_rows_either_side_of_the_limit(self):
		for controller, doctype, values in (
			(WhatsAppMessageLog, "WhatsApp Message Log", {"phone_number": "2340000000001", "message_body": "x"}),
			(EstateNotificationLog, "Estate Notification Log", {"template_key": "k", "status": "Sent", "channel": "Email"}),
		):
			names = []
			for age in (DAYS[doctype] - 1, DAYS[doctype] + 1):
				doc = frappe.get_doc({"doctype": doctype, "message_id": frappe.generate_hash(length=14), **values}).insert(ignore_permissions=True, ignore_mandatory=True)
				frappe.db.set_value(doctype, doc.name, "creation", add_to_date(now_datetime(), days=-age), update_modified=False)
				names.append(doc.name)
			controller.clear_old_logs(DAYS[doctype])
			self.assertEqual([bool(frappe.db.exists(doctype, n)) for n in names], [True, False], doctype)
