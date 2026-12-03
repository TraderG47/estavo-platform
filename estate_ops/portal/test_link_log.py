import time
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from estate_ops.payments import portal as payments_portal
from estate_ops.portal import issuelink, link_log, paylink
from estate_ops.whatsapp.auth_links import generate_login_link, generate_reset_link

USER = "link-log-test@residents.invalid"
AGENT = "LinkLogTest/1.0"


class TestLinkLog(IntegrationTestCase):
	"""record() commits, so everything made here is removed again."""

	def setUp(self):
		frappe.set_user("Administrator")
		self.ip = f"test-{frappe.generate_hash(length=10)}"
		self.old_ip = getattr(frappe.local, "request_ip", None)
		self.old_request = getattr(frappe.local, "request", None)
		self.old_form = frappe.local.form_dict
		frappe.local.request_ip = self.ip
		self.request("/")
		if not frappe.db.exists("User", USER):
			frappe.get_doc({"doctype": "User", "email": USER, "first_name": "Link Log", "send_welcome_email": 0, "user_type": "Website User"}).insert(ignore_permissions=True)
		frappe.db.commit()
		self.forget_counts()
		patcher = patch("estate_ops.payments.gateway.email_system_managers")
		self.mail = patcher.start()
		self.addCleanup(patcher.stop)

	def tearDown(self):
		frappe.local.request_ip, frappe.local.request, frappe.local.form_dict = self.old_ip, self.old_request, self.old_form
		frappe.db.rollback()
		frappe.db.delete("Activity Log", {"ip_address": self.ip})
		frappe.db.delete("Link Trace", {"user": USER})
		frappe.delete_doc("User", USER, force=True, ignore_permissions=True)
		frappe.db.commit()
		self.forget_counts()

	def forget_counts(self):
		for key in (f"user:{USER}", "alerts"):
			frappe.cache.delete(frappe.cache.make_key(f"estate_linkfail:{key}"))
		frappe.cache.delete(frappe.cache.make_key(f"estate_linkfail_alerted:user:{USER}"))

	def request(self, path, query=None, method="GET"):
		frappe.local.request = Request(EnvironBuilder(path=path, query_string=query, method=method, headers={"User-Agent": AGENT}).get_environ())

	def rows(self):
		return frappe.get_all("Activity Log", filters={"ip_address": self.ip}, fields=["subject", "operation", "status", "user", "full_name", "content", "estate_user_agent"], order_by="creation asc")

	def open_password_link(self, key):
		self.request("/update-password", {"key": key})
		link_log.before_request()

	def assert_no_secret(self, *secrets):
		for table in ("Activity Log", "Link Trace", "Error Log"):
			for row in frappe.get_all(table, fields=["*"], filters={"creation": [">", add_to_date(now_datetime(), minutes=-5)]}):
				for secret in secrets:
					self.assertNotIn(secret, str(row), f"a key or token was stored in {table}")

	def new_key(self):
		return frappe.get_doc("User", USER)._reset_password().split("key=")[1]

	def test_row_shape_for_an_unknown_key(self):
		key = frappe.generate_hash()
		self.open_password_link(key)
		[row] = self.rows()
		self.assertEqual((row.subject, row.operation, row.status, row.user or "", row.full_name or "", row.content, row.estate_user_agent), ("Invalid password reset link", "Login", "Failed", "", "", "Opened", AGENT))
		self.assert_no_secret(key)

	def test_valid_key_is_not_logged(self):
		self.open_password_link(self.new_key())
		self.assertEqual(self.rows(), [])

	def test_expired_key_names_the_user(self):
		key = self.new_key()
		frappe.db.set_value("User", USER, "last_reset_password_key_generated_on", add_to_date(now_datetime(), days=-3))
		self.open_password_link(key)
		[row] = self.rows()
		self.assertEqual((row.subject, row.user), ("Expired password reset link used", USER))
		self.assert_no_secret(key)

	def test_submit_calls_core_and_marks_a_used_key(self):
		key = self.new_key()
		frappe.local.response.pop("http_status_code", None)
		with patch("frappe.core.doctype.user.user.update_password", return_value="/me") as core:
			self.assertEqual(link_log.update_password(new_password="x", key=key), "/me")
		core.assert_called_once_with(new_password="x", logout_all_sessions=0, key=key, old_password=None)
		self.assertEqual(self.rows(), [])
		frappe.db.set_value("User", USER, "reset_password_key", "")  # what core does on success
		self.open_password_link(key)
		[row] = self.rows()
		self.assertEqual((row.subject, row.user), ("Already-used password reset link", USER))
		self.assert_no_secret(key)

	def test_failed_submit_answers_as_core_does(self):
		key = frappe.generate_hash()
		self.request("/api/method/x", method="POST")
		out = link_log.update_password(new_password="Qz8!vLm2#pXr9@Tn", key=key)
		self.assertEqual(out, "The reset password link has either been used before or is invalid")
		self.assertEqual(frappe.local.response.get("http_status_code"), 410)
		frappe.local.response.pop("http_status_code", None)
		self.assertEqual([(r.subject, r.content) for r in self.rows()], [("Invalid password reset link", "Submitted")])

	def test_whatsapp_reset_link_expired(self):
		key = generate_reset_link(USER).split("key=")[1]
		frappe.db.set_value("User", USER, "last_reset_password_key_generated_on", add_to_date(now_datetime(), days=-3))
		self.open_password_link(key)
		self.assertEqual([(r.subject, r.user) for r in self.rows()], [("Expired WhatsApp RESET link", USER)])

	def test_whatsapp_login_link_expired_used_and_unknown(self):
		expired = generate_login_link(USER)[0].split("key=")[1]
		used = generate_login_link(USER)[0].split("key=")[1]
		frappe.db.commit()
		for key in (expired, used):
			frappe.cache.delete_value(f"one_time_login_key:{key}")
		link_log.mark_used(used, link_log.LOGIN_LINK, USER)
		unknown = frappe.generate_hash()
		for key in (expired, used, unknown):
			link_log.check_login_key(key)
		self.assertEqual([(r.subject, r.user or "") for r in self.rows()],
			[("Expired WhatsApp LOGIN link", USER), ("Already-used WhatsApp LOGIN link", USER), ("Invalid or expired login link", "")])
		self.assert_no_secret(expired, used, unknown)

	def test_login_via_key_marks_a_spent_key_and_logs_a_second_use(self):
		key = generate_login_link(USER)[0].split("key=")[1]

		def core(key):
			frappe.cache.delete_value(f"one_time_login_key:{key}")

		with patch("frappe.www.login.login_via_key", side_effect=core) as called:
			link_log.login_via_key(key=key)
			self.assertEqual(self.rows(), [])
			link_log.login_via_key(key=key)
		self.assertEqual(called.call_count, 2)
		self.assertEqual([r.subject for r in self.rows()], ["Already-used WhatsApp LOGIN link"])

	def test_pay_and_issue_links(self):
		old = time.time() - 30 * 86400
		expired = paylink.make_token("No Such Customer", now=old)
		tampered = paylink.make_token("No Such Customer")[:-2] + "zz"
		gone = paylink.make_token("No Such Customer")
		for token in (expired, tampered, gone):
			link_log.pay_link(token)
		for token in (issuelink.make_token("ISS-NONE", now=old), "garbage", issuelink.make_token("ISS-NONE")):
			link_log.issue_link(token)
		self.assertEqual([r.subject for r in self.rows()],
			["Expired pay link", "Tampered pay link", "Invalid pay link", "Expired issue link", "Tampered issue link", "Invalid issue link"])
		self.assert_no_secret(expired, tampered, gone)

	def test_pay_submit_is_logged_and_polling_is_not(self):
		with self.assertRaises(frappe.PermissionError):
			payments_portal.status("KBE-NONE", token="bad.token")
		self.assertEqual(self.rows(), [])
		with self.assertRaises(frappe.PermissionError):
			payments_portal.quote("U", "everything", token="bad.token")
		self.assertEqual([(r.subject, r.content) for r in self.rows()], [("Tampered pay link", "Submitted")])

	def test_cap_per_address_then_counting_only(self):
		for _i in range(link_log.ROWS_PER_IP_PER_HOUR + 5):
			link_log.record("Invalid password reset link")
		rows = self.rows()
		self.assertEqual(len(rows), link_log.ROWS_PER_IP_PER_HOUR)
		self.assertEqual(sum("5 further failed attempt(s)" in r.content for r in rows), 1)

	def test_one_alert_above_the_threshold(self):
		with patch.object(link_log, "threshold", return_value=10):
			for _i in range(10):
				link_log.record("Tampered pay link")
			self.mail.assert_not_called()
			for _i in range(15):
				link_log.record("Tampered pay link")
		self.assertEqual(self.mail.call_count, 1)
		self.assertIn(self.ip, self.mail.call_args[0][1])

	def test_one_alert_for_one_user_across_addresses(self):
		addresses = [f"{self.ip}-{i}" for i in range(4)]
		try:
			with patch.object(link_log, "threshold", return_value=3):
				for address in addresses:
					frappe.local.request_ip = address
					link_log.record("Expired password reset link used", USER)
			self.assertEqual(self.mail.call_count, 1)
			self.assertIn(USER, self.mail.call_args[0][1])
		finally:
			frappe.db.delete("Activity Log", {"ip_address": ["in", addresses]})
			frappe.db.commit()

	def test_a_logging_fault_does_not_reach_the_visitor(self):
		with patch.object(link_log, "_count", side_effect=RuntimeError("redis")), patch("frappe.log_error"):
			self.assertIsNone(link_log.record("Invalid password reset link"))

	def test_core_methods_are_wrapped(self):
		self.assertEqual(frappe.override_whitelisted_method("frappe.core.doctype.user.user.update_password"), "estate_ops.portal.link_log.update_password")
		self.assertEqual(frappe.override_whitelisted_method("frappe.www.login.login_via_key"), "estate_ops.portal.link_log.login_via_key")

	def test_threshold_setting(self):
		self.assertEqual(frappe.get_meta("Estate Settings").get_field("failed_link_alert_threshold").default, "10")
		self.assertGreaterEqual(link_log.threshold(), 1)
