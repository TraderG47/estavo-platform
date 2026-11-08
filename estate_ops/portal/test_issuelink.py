"""/i/<token>: a 7-day, no-session link that opens one issue and nothing else."""

import importlib
import time
from unittest.mock import patch

import frappe

from estate_ops.portal import actions, issuelink, issues, paylink
from estate_ops.portal.test_resident_pages import PNG, PagesBase, Upload
from estate_ops.utils.estate_test_fixtures import make_customer


def link_page(token):
	module = importlib.import_module("estate_ops.www.my-estate.issuelink")
	frappe.local.form_dict = frappe._dict(token=token)
	frappe.local.response = frappe._dict()
	return module.get_context(frappe._dict())


class TestIssueLink(PagesBase):
	def setUp(self):
		super().setUp()
		patcher = patch.object(frappe, "sendmail")
		patcher.start()
		self.addCleanup(patcher.stop)
		self.issue = issues.raise_issue(self.rita.name, self.customer.name, "Maintenance", "Leak", "There is a leak")
		self.token = issuelink.make_token(self.issue.name)

	def as_guest(self):
		frappe.set_user("Guest")
		self.addCleanup(frappe.set_user, "Administrator")

	def test_token_opens_the_thread_without_a_session(self):
		self.as_guest()
		context = link_page(self.token)
		self.assertEqual((context.state, context.issue.name), ("ok", self.issue.name))
		self.assertEqual(context.thread[0]["text"], "There is a leak")
		self.assertEqual(frappe.session.user, "Guest")  # nobody was logged in

	def test_valid_for_seven_days_then_expired_with_the_message(self):
		self.assertEqual(issuelink.read_token(self.token, now=time.time() + 6 * 86400), (self.issue.name, "ok"))
		self.assertEqual(issuelink.read_token(self.token, now=time.time() + 8 * 86400), (None, "expired"))
		self.as_guest()
		old = issuelink.make_token(self.issue.name, now=time.time() - 9 * 86400)
		context = link_page(old)
		self.assertEqual(context.state, "expired")
		import estate_ops.www as www

		path = importlib.import_module("estate_ops.www.my-estate.issuelink").__file__.replace(".py", ".html")
		html = frappe.render_template(open(path).read().split("{% block estate_body %}")[1].rsplit("{% endblock %}", 1)[0], context)
		self.assertIn("This link has expired, send LOGIN on WhatsApp to open your account.", html)

	def test_tampered_or_foreign_tokens_are_refused(self):
		payload, signature = self.token.split(".")
		other = frappe.get_doc({"doctype": "Issue", "subject": "Other", "customer": make_customer("Other House").name, "raised_by": "x@example.com"}).insert(ignore_permissions=True)
		forged = issuelink.make_token(other.name).split(".")[0] + "." + signature  # another issue, this issue's signature
		for bad in (self.token[:-2] + "xx", "x" + self.token, "", None, "a.b", payload, forged):
			self.assertEqual(issuelink.read_token(bad)[1], "invalid", bad)
		# a pay token is not an issue token (and an issue token is not a pay token)
		self.assertEqual(issuelink.read_token(paylink.make_token(self.customer.name))[1], "invalid")
		self.assertEqual(paylink.read_token(self.token)[1], "invalid")

	def test_actions_work_for_this_issue_only(self):
		self.as_guest()
		issuelink.act(self.token, comment="It is getting worse")
		frappe.set_user("Administrator")
		self.assertEqual([m["text"] for m in issues.thread(issues.own_issue(self.issue.name, self.customer.name))][-1], "It is getting worse")
		self.as_guest()
		with patch.object(frappe, "request", frappe._dict(files=frappe._dict(getlist=lambda k: [Upload("p.png", PNG)]))):
			issuelink.act(self.token, comment="photo")
		self.assertTrue(frappe.get_all("File", filters={"attached_to_doctype": "Communication"}))
		frappe.set_user("Administrator")
		frappe.db.set_value("Issue", self.issue.name, "status", "Resolved")
		self.as_guest()
		issuelink.act(self.token, action="reopen", comment="It is back")
		self.assertEqual(frappe.db.get_value("Issue", self.issue.name, "status"), "Open")
		frappe.db.set_value("Issue", self.issue.name, "status", "Resolved")
		issuelink.act(self.token, action="confirm")
		self.assertEqual(frappe.db.get_value("Issue", self.issue.name, "status"), "Closed")

	def test_an_expired_or_bad_token_can_do_nothing(self):
		self.as_guest()
		old = issuelink.make_token(self.issue.name, now=time.time() - 9 * 86400)
		for token in (old, self.token[:-2] + "xx"):
			with self.assertRaises(frappe.PermissionError):
				issuelink.act(token, comment="x")

	def test_no_access_to_any_other_issue_file_or_page(self):
		other_customer = make_customer("Other House 2")
		other = frappe.get_doc({"doctype": "Issue", "subject": "Theirs", "customer": other_customer.name, "raised_by": "x@example.com"}).insert(ignore_permissions=True)
		issues.attach("Issue", other.name, [("a.png", PNG)])
		theirs = frappe.get_all("File", filters={"attached_to_name": other.name}, pluck="name")[0]
		self.as_guest()
		with self.assertRaises(frappe.PermissionError):
			issuelink.file(self.token, theirs)  # another issue's photo
		for name in ("index", "invoices", "payments", "profile", "access_codes", "household", "home", "issues", "pay"):
			module = importlib.import_module(f"estate_ops.www.my-estate.{name}")
			frappe.local.form_dict = frappe._dict(token=self.token, issue=other.name, customer=self.customer.name)
			with self.assertRaises(Exception):
				module.get_context(frappe._dict())
		with self.assertRaises(Exception):
			actions.issue_file(theirs)
		self.assertEqual(frappe.session.user, "Guest")

	def test_staff_reply_whatsapp_carries_the_token_link(self):
		from estate_ops.utils.estate_test_fixtures import set_estate_setting
		from estate_ops.whatsapp import notify

		set_estate_setting(self, self.company, notifications_enabled=1, wa_template_issue_update="kingsbay_issue_update")
		with patch("estate_ops.whatsapp.notify.client.send_template_message") as tmpl:
			notify.send_issue_reply(self.issue.name, "COMM-1")
		link = tmpl.call_args.args[2][1]
		self.assertIn("/i/", link)
		token = link.rsplit("/i/", 1)[1]
		self.assertEqual(issuelink.read_token(token), (self.issue.name, "ok"))
