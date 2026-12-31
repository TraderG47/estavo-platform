"""Meta template submission and status sync, with the Graph API mocked."""

from unittest.mock import MagicMock, patch

import frappe

from estate_ops import branding
from frappe.tests import IntegrationTestCase

from estate_ops.utils.estate_test_fixtures import make_company
from estate_ops.whatsapp import template_api as api

GET = "estate_ops.whatsapp.template_api.requests.get"
POST = "estate_ops.whatsapp.template_api.requests.post"
DT = api.DOCTYPE
ORDER = [
	"estavo_invoice_issued", "estavo_payment_receipt", "estavo_payment_reminder",
	"estavo_number_confirmation", "estavo_household_invite", "estavo_landlord_overdue",
	"estavo_issue_update", "estavo_monthly_statement", "estavo_levy_notice",
	"estavo_pre_due_reminder", "estavo_overdue_notice", "estavo_account_suspended",
	"estavo_services_restored", "estavo_lawma_reminder", "estavo_credit_low", "estavo_role_change", "estavo_visitor_pass_used", "estavo_visitor_pass_checkin",
	"estavo_access_hold", "estavo_access_hold_payment", "estavo_access_hold_lifted",
	"estavo_moveout_clearance_request", "estavo_moveout_cleared", "estavo_moveout_override_notice", "estavo_moveout_debt_transfer",
	"estavo_ownership_change_submitted", "estavo_ownership_change_approved", "estavo_new_owner_welcome", "estavo_owner_changed_tenant_notice",
	"estavo_new_notice", "estavo_internet_paused", "estavo_internet_restored", "estavo_current_balance",
]


def response(payload, ok=True, status=200):
	r = MagicMock()
	r.ok, r.status_code = ok, status
	r.json.return_value = payload
	r.text = str(payload)
	return r


def portal_url():
	return branding.portal_url().rstrip("/")


class TemplateApiBase(IntegrationTestCase):
	def setUp(self):
		frappe.conf["estavo_support_email"] = "support@example.com"  # the platform's support address (phase 4: not hard-coded)
		self.addCleanup(frappe.conf.pop, "estavo_support_email", None)
		frappe.conf.whatsapp_business_account_id = "999000111"
		frappe.conf.whatsapp_access_token = "test-token"
		self.company = make_company()
		# Start from a clean slate for these rows (rolled back in tearDown).
		frappe.db.delete(DT)
		api.ensure_rows()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		# sync/submit commit (as in production), so undo their traces explicitly.
		frappe.db.delete(DT)
		for t in api.TEMPLATES:
			if frappe.db.exists("Estate Settings", self.company):
				frappe.db.set_value("Estate Settings", self.company, t["field"], "")
		frappe.db.commit()
		frappe.conf.pop("whatsapp_business_account_id", None)
		if frappe.conf.get("whatsapp_access_token") == "test-token":
			frappe.conf.pop("whatsapp_access_token", None)

	def settings(self):
		if not frappe.db.exists("Estate Settings", self.company):
			frappe.get_doc({"doctype": "Estate Settings", "company": self.company}).insert(ignore_permissions=True)
		for t in api.TEMPLATES:
			frappe.db.set_value("Estate Settings", self.company, t["field"], "")
		return self.company


class TestReworded(TemplateApiBase):
	def test_the_new_version_takes_the_setting_and_the_old_one_never_takes_it_back(self):
		company = self.settings()
		old, new = "estavo_account_suspended", "estavo_account_suspended_v2"
		self.assertTrue(frappe.db.exists(DT, new))
		self.assertEqual(api.current_row("account_suspended"), new)
		if not frappe.db.exists(DT, old):  # a site that had the first wording has its row
			frappe.get_doc({"doctype": DT, "template_key": "account_suspended", "template_name": old, "version": 1,
				"status": "APPROVED", "category": "UTILITY", "language": "en", "estate_settings_field": "wa_template_suspended"}).insert(ignore_permissions=True)
		frappe.db.set_value("Estate Settings", company, "wa_template_suspended", old)
		for name in (new, old):  # both approved at Meta: whichever is read last, the newer stays
			api.fill_settings(frappe.get_doc(DT, name))
			self.assertEqual(frappe.db.get_value("Estate Settings", company, "wa_template_suspended"), new)

	def test_the_month_count_goes_only_to_the_first_wording(self):
		from estate_ops.billing import reminders

		for template, expected in (("estavo_account_suspended", ["House 1", "1", "₦5,000"]), ("estavo_account_suspended_v2", ["House 1", "₦5,000"])):
			with patch.object(reminders, "unit_address", return_value="House 1"), \
				patch.object(reminders.notify, "billing_recipients", return_value=[("c", self.company)]), \
				patch.object(reminders.notify, "template_name", return_value=template), \
				patch.object(reminders.notify, "send") as send, \
				patch.object(reminders.paylink, "make_token", return_value="t"), patch.object(reminders.paylink, "pay_url", return_value="u"):
				reminders.send_suspended("UNIT-X", "CUSTOMER-X", {"months_owed": 1}, 5000)
			self.assertEqual(send.call_args.args[3], expected)


class TestSubmission(TemplateApiBase):
	def test_definitions_match_submission_order(self):
		self.assertEqual([t["name"] for t in api.TEMPLATES][:len(ORDER)], ORDER)
		self.assertEqual([t["name"] for t in api.TEMPLATES if t.get("hold")], [])
		self.assertEqual([t["name"] for t in api.TEMPLATES if not t.get("hold")], ORDER)

	def test_pay_now_buttons_are_dynamic_pay_links_and_restored_stays_static(self):
		by = {t["key"]: t for t in api.TEMPLATES}
		for key in ("pre_due_reminder", "overdue_notice", "account_suspended", "lawma_reminder", "credit_low"):
			button = by[key]["buttons"][0]
			self.assertEqual(button["url"], api.PORTAL + "/p/{{1}}", key)  # the site's URL goes in at submission
			self.assertEqual(button["text"], "Pay now")
			self.assertTrue(button["example"][0].startswith(api.PORTAL + "/p/"))
		self.assertEqual(by["services_restored"]["buttons"][0], {"type": "URL", "text": "View account", "url": api.PORTAL + "/my-estate"})
		self.assertIn("unpaid estate charges (excluding LAWMA)", by["overdue_notice"]["body"])
		self.assertIn("overdue estate charges (excluding LAWMA)", by["account_suspended"]["body"])
		self.assertNotIn("months", by["account_suspended"]["body"])

	def test_payloads_meet_meta_format(self):
		for t in api.TEMPLATES:
			p = api.build_payload(t, t["name"])
			self.assertEqual((p["category"], p["language"]), ("UTILITY", "en"))
			body = p["components"][0]
			self.assertEqual(body["type"], "BODY")
			n = t["body"].count("{{")
			self.assertEqual(len(body["example"]["body_text"][0]), n)  # one sample per variable
			self.assertNotRegex(t["body"], r"^\{\{|\}\}[.!?]?$")  # variable not first or last
			self.assertEqual(p["components"][1], {"type": "FOOTER", "text": t.get("footer", "Powered by ESTAVO")})

	def test_button_shapes(self):
		by = {t["key"]: api.build_payload(t, t["name"]) for t in api.TEMPLATES}
		pay = by["invoice_issued"]["components"][2]["buttons"][0]
		self.assertEqual(pay, {"type": "URL", "text": "Pay now", "url": portal_url() + "/my-estate/pay"})
		rec = by["payment_receipt"]["components"][2]["buttons"][0]
		self.assertTrue(rec["url"].endswith("/my-estate/receipt/{{1}}"))
		self.assertEqual(rec["example"], [portal_url() + "/my-estate/receipt/ACC-PAY-2026-00045"])
		self.assertEqual([b["text"] for b in by["verification_prompt"]["components"][2]["buttons"]], ["YES", "NO"])
		self.assertEqual({b["type"] for b in by["verification_prompt"]["components"][2]["buttons"]}, {"QUICK_REPLY"})
		self.assertEqual(by["household_invite"]["components"][2]["buttons"], [{"type": "QUICK_REPLY", "text": "Confirm"}])
		self.assertEqual(len(by["landlord_escalation"]["components"]), 2)  # no buttons

	def test_submit_all_posts_in_order_and_records_status(self):
		sent = []

		def post(url, json=None, headers=None, timeout=None):
			sent.append((url, json, headers))
			return response({"id": f"id-{len(sent)}", "status": "PENDING", "category": "UTILITY"})

		with patch(GET, return_value=response({"data": []})), patch(POST, side_effect=post):
			results = api.submit_all()
		self.assertEqual([s[1]["name"] for s in sent], [n + "_v2" if n == "estavo_account_suspended" else n for n in ORDER])
		self.assertTrue(all("/999000111/message_templates" in s[0] for s in sent))
		self.assertEqual(sent[0][2]["Authorization"], "Bearer test-token")
		self.assertTrue(all(r["submitted"] and r["status"] == "PENDING" for r in results[:33]))
		self.assertEqual(len(sent), 33)
		self.assertEqual(frappe.db.get_value(DT, ORDER[0], "meta_template_id"), "id-1")

	def test_existing_template_is_not_resubmitted(self):
		remote = {"data": [{"id": "77", "name": ORDER[0], "status": "APPROVED", "category": "UTILITY", "language": "en"}]}

		def post(url, json=None, headers=None, timeout=None):
			return response({"id": "x", "status": "PENDING", "category": "UTILITY"})

		with patch(GET, return_value=response(remote)), patch(POST, side_effect=post) as posted:
			results = api.submit_all()
		self.assertEqual(posted.call_count, 32)  # all but the existing one
		self.assertNotIn(ORDER[0], [c.kwargs["json"]["name"] for c in posted.call_args_list])
		self.assertEqual((results[0]["submitted"], results[0]["status"]), (False, "APPROVED"))
		self.assertEqual(frappe.db.get_value(DT, ORDER[0], "status"), "APPROVED")

	def test_one_failure_does_not_stop_the_rest(self):
		def post(url, json=None, headers=None, timeout=None):
			if json["name"] == ORDER[1]:
				return response({"error": {"message": "Invalid parameter", "code": 100, "error_subcode": 2388}}, ok=False, status=400)
			return response({"id": "i", "status": "PENDING", "category": "UTILITY"})

		with patch(GET, return_value=response({"data": []})), patch(POST, side_effect=post):
			results = api.submit_all()
		self.assertEqual(results[1]["status"], "ERROR")
		self.assertIn("Invalid parameter", frappe.db.get_value(DT, ORDER[1], "last_error"))
		self.assertEqual([r["status"] for r in results[:9]].count("PENDING"), 8)

	def test_missing_waba_id_is_a_clear_error(self):
		frappe.conf.pop("whatsapp_business_account_id", None)
		with self.assertRaises(frappe.ValidationError):
			api.fetch_remote()


class TestSync(TemplateApiBase):
	def remote(self, **rows):
		return response({"data": [{"id": "1", "name": n, "language": "en", **v} for n, v in rows.items()]})

	def test_approval_fills_estate_settings(self):
		company = self.settings()
		with patch(GET, return_value=self.remote(estavo_invoice_issued={"status": "APPROVED", "category": "UTILITY"})):
			api.sync_statuses()
		self.assertEqual(frappe.db.get_value("Estate Settings", company, "wa_template_invoice_issued"), "estavo_invoice_issued")
		self.assertEqual(frappe.db.get_value(DT, "estavo_invoice_issued", "status"), "APPROVED")

	def test_approval_does_not_overwrite_a_different_name(self):
		company = self.settings()
		frappe.db.set_value("Estate Settings", company, "wa_template_issue_update", "someone_elses_template")
		with patch(GET, return_value=self.remote(estavo_issue_update={"status": "APPROVED", "category": "UTILITY"})):
			api.sync_statuses()
		self.assertEqual(frappe.db.get_value("Estate Settings", company, "wa_template_issue_update"), "someone_elses_template")

	def test_newer_version_replaces_older_one(self):
		company = self.settings()
		frappe.db.set_value("Estate Settings", company, "wa_template_levy_notice", "estavo_levy_notice")
		frappe.get_doc({"doctype": DT, "template_key": "levy_notice", "template_name": "estavo_levy_notice_v2", "version": 2}).insert(ignore_permissions=True)
		with patch(GET, return_value=self.remote(estavo_levy_notice_v2={"status": "APPROVED", "category": "UTILITY"})):
			api.sync_statuses()
		self.assertEqual(frappe.db.get_value("Estate Settings", company, "wa_template_levy_notice"), "estavo_levy_notice_v2")

	def test_pending_leaves_settings_alone(self):
		company = self.settings()
		with patch(GET, return_value=self.remote(estavo_invoice_issued={"status": "PENDING", "category": "UTILITY"})):
			api.sync_statuses()
		self.assertFalse(frappe.db.get_value("Estate Settings", company, "wa_template_invoice_issued"))

	def test_rejection_emails_support_once_with_reason(self):
		data = self.remote(estavo_payment_receipt={"status": "REJECTED", "category": "UTILITY", "rejected_reason": "INVALID_FORMAT"})
		with patch(GET, return_value=data), patch("estate_ops.whatsapp.template_api.frappe.sendmail") as mail:
			api.sync_statuses()
			api.sync_statuses()  # second run: same outcome, no second email
		self.assertEqual(mail.call_count, 1)
		kwargs = mail.call_args.kwargs
		self.assertEqual(kwargs["recipients"], api.support_recipients())
		self.assertIn("INVALID_FORMAT", kwargs["message"])
		self.assertEqual(frappe.db.get_value(DT, "estavo_payment_receipt", "rejection_reason"), "INVALID_FORMAT")

	def test_marketing_recategorisation_emails_and_does_not_fill_settings(self):
		company = self.settings()
		data = self.remote(estavo_payment_reminder={"status": "APPROVED", "category": "MARKETING", "previous_category": "UTILITY"})
		with patch(GET, return_value=data), patch("estate_ops.whatsapp.template_api.frappe.sendmail") as mail:
			api.sync_statuses()
		self.assertEqual(mail.call_count, 1)
		self.assertIn("MARKETING", mail.call_args.kwargs["message"])
		self.assertFalse(frappe.db.get_value("Estate Settings", company, "wa_template_payment_reminder"))
		self.assertEqual(frappe.db.get_value(DT, "estavo_payment_reminder", "previous_category"), "UTILITY")

	def test_sync_without_waba_does_nothing(self):
		frappe.conf.pop("whatsapp_business_account_id", None)
		with patch(GET) as get:
			out = api.sync_statuses()
		get.assert_not_called()
		self.assertIn("skipped", out)

	def test_job_is_scheduled_every_six_hours(self):
		from estate_ops import hooks

		self.assertEqual(hooks.scheduler_events["cron"]["0 */6 * * *"], ["estate_ops.whatsapp.template_api.sync_statuses"])


class TestNewVersion(TemplateApiBase):
	def test_new_version_is_named_v2_then_v3(self):
		with patch(GET, return_value=response({"data": []})), patch(POST, return_value=response({"id": "z", "status": "PENDING", "category": "UTILITY"})) as post:
			first = api.submit_new_version("estavo_issue_update")
			second = api.submit_new_version("estavo_issue_update_v2")
		self.assertEqual(first["template_name"], "estavo_issue_update_v2")
		self.assertEqual(second["template_name"], "estavo_issue_update_v3")
		self.assertEqual(post.call_args_list[0].kwargs["json"]["name"], "estavo_issue_update_v2")
		self.assertEqual(frappe.db.get_value(DT, "estavo_issue_update_v2", "version"), 2)

	def test_plain_user_cannot_submit(self):
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			api.submit_new_version("estavo_issue_update")

	def test_estate_manager_can_submit(self):
		user = "tpl.manager@example.com"
		if not frappe.db.exists("User", user):
			frappe.get_doc({"doctype": "User", "email": user, "first_name": "Tpl", "send_welcome_email": 0, "roles": [{"role": "Estate Administrator"}]}).insert(ignore_permissions=True)
		else:  # a user kept from an earlier run may hold a retired role
			frappe.get_doc("User", user).add_roles("Estate Administrator")
		frappe.set_user(user)
		with patch(GET, return_value=response({"data": []})), patch(POST, return_value=response({"id": "z", "status": "PENDING", "category": "UTILITY"})):
			out = api.submit_new_version("estavo_levy_notice")
		self.assertEqual(out["template_name"], "estavo_levy_notice_v2")

	def test_master_switch_is_untouched(self):
		from estate_ops.estate_ops.doctype.estate_settings.estate_settings import DEFAULTS

		self.assertEqual(DEFAULTS["notifications_enabled"], 0)
