"""estate_ops/mailsetup.py: the credentials file becomes a default outgoing Email Account; no secret is ever returned."""
import os
import tempfile
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops import mailsetup

KEY = "brevo-key-0123456789abcdef"
GOOD = f"# Brevo\nSMTP_HOST=smtp-relay.brevo.com\nSMTP_PORT=587\nSMTP_LOGIN=login@example.com\nSMTP_KEY={KEY}\nSMTP_FROM='alerts@flexsourceltd.com'\n"


class TestMailSetup(IntegrationTestCase):
	def setUp(self):
		self.commit = patch.object(frappe.db, "commit")
		self.commit.start()
		self.addCleanup(self.commit.stop)
		self.file = tempfile.NamedTemporaryFile("w", delete=False)
		self.addCleanup(os.unlink, self.file.name)
		self.write(GOOD)

	def write(self, text):
		with open(self.file.name, "w") as f:
			f.write(text)

	def test_parse(self):
		self.assertEqual(mailsetup.parse_env("a=1\n# c\n\nexport B = 'two'\nbad line\nC=\"3\"\n"), {"a": "1", "B": "two", "C": "3"})

	def test_a_missing_or_incomplete_file_is_refused_without_showing_values(self):
		with self.assertRaises(frappe.ValidationError):
			mailsetup.read(self.file.name + ".nope")
		self.write("SMTP_HOST=h\nSMTP_KEY=secret-value-abc\n")
		with self.assertRaises(frappe.ValidationError) as cm:
			mailsetup.read(self.file.name)
		self.assertIn("SMTP_LOGIN", str(cm.exception))
		self.assertNotIn("secret-value-abc", str(cm.exception))
		for bad in (GOOD.replace("587", "five"), GOOD.replace("alerts@flexsourceltd.com", "not-an-address")):
			self.write(bad)
			with self.assertRaises(frappe.ValidationError):
				mailsetup.read(self.file.name)

	def test_apply_makes_the_default_outgoing_account_and_returns_no_secret(self):
		with patch("frappe.email.doctype.email_account.email_account.EmailAccount.validate_smtp_conn"):
			out = mailsetup.apply(self.file.name)
			again = mailsetup.apply(self.file.name)  # repeatable
		self.assertEqual(out, again)
		self.assertNotIn(KEY, str(out))
		self.assertNotIn("login@example.com", str(out))
		doc = frappe.get_doc("Email Account", mailsetup.ACCOUNT)
		self.assertEqual((doc.smtp_server, str(doc.smtp_port), doc.use_tls, doc.enable_outgoing, doc.default_outgoing, doc.login_id, doc.email_id),
		                 ("smtp-relay.brevo.com", "587", 1, 1, 1, "login@example.com", "alerts@flexsourceltd.com"))
		self.assertEqual(frappe.db.count("Email Account", {"email_account_name": mailsetup.ACCOUNT}), 1)

	def test_send_test_reports_sent_or_the_kind_of_failure_only(self):
		with patch("frappe.sendmail") as mail:
			self.assertEqual(mailsetup.send_test("a@example.com")["sent"], True)
		self.assertEqual(mail.call_args.kwargs["recipients"], ["a@example.com"])
		self.assertTrue(mail.call_args.kwargs["now"])
		with patch("frappe.sendmail", side_effect=frappe.OutgoingEmailError("login failed for login@example.com")):
			out = mailsetup.send_test("a@example.com")
		self.assertEqual((out["sent"], out["error"]), (False, "OutgoingEmailError"))
		self.assertNotIn("login@example.com", str(out))
