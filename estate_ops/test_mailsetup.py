"""estate_ops/mailsetup.py: the credentials file becomes three outgoing Email Accounts (alerts, billing, noreply); no secret is ever returned."""
import os
import tempfile
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops import mailsetup

KEY = "app-password-0123456789"
GOOD = (f"# Google Workspace relay\nSMTP_LOGIN=ops@flexsourceltd.com\nSMTP_KEY={KEY}\nMAIL_FROM_ALERTS=alerts@flexsourceltd.com\n"
        "MAIL_FROM_BILLING='billing@flexsourceltd.com'\nMAIL_FROM_NOREPLY=noreply@flexsourceltd.com\n")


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

	def test_the_google_relay_is_the_default_and_587_is_starttls(self):
		roles = mailsetup.read(self.file.name)
		self.assertEqual({r: (s["host"], s["port"]) for r, s in roles.items()}, {r: ("smtp-relay.gmail.com", 587) for r in mailsetup.ROLES})
		self.assertEqual(roles["billing"]["address"], "billing@flexsourceltd.com")  # a quoted value
		self.assertEqual({s["login"] for s in roles.values()}, {"ops@flexsourceltd.com"})

	def test_a_role_can_use_another_provider_without_code_changes(self):
		self.write(GOOD + "MAIL_NOREPLY_HOST=smtp.bulk.example\nMAIL_NOREPLY_PORT=465\nMAIL_NOREPLY_LOGIN=bulk-user\nMAIL_NOREPLY_KEY=bulk-key\n")
		roles = mailsetup.read(self.file.name)
		self.assertEqual((roles["noreply"]["host"], roles["noreply"]["port"], roles["noreply"]["login"], roles["noreply"]["key"]),
		                 ("smtp.bulk.example", 465, "bulk-user", "bulk-key"))
		self.assertEqual((roles["alerts"]["host"], roles["alerts"]["login"]), ("smtp-relay.gmail.com", "ops@flexsourceltd.com"))  # the others unchanged

	def test_a_missing_or_incomplete_file_is_refused_without_showing_values(self):
		with self.assertRaises(frappe.ValidationError):
			mailsetup.read(self.file.name + ".nope")
		self.write(f"SMTP_KEY={KEY}\nMAIL_FROM_ALERTS=alerts@flexsourceltd.com\n")
		with self.assertRaises(frappe.ValidationError) as cm:
			mailsetup.read(self.file.name)
		for name in ("SMTP_LOGIN", "MAIL_FROM_BILLING", "MAIL_FROM_NOREPLY"):
			self.assertIn(name, str(cm.exception))
		self.assertNotIn(KEY, str(cm.exception))
		for bad in (GOOD + "SMTP_PORT=five\n", GOOD.replace("alerts@flexsourceltd.com", "not-an-address")):
			self.write(bad)
			with self.assertRaises(frappe.ValidationError):
				mailsetup.read(self.file.name)

	def test_apply_makes_three_accounts_with_noreply_as_the_default_and_returns_no_secret(self):
		with patch("frappe.email.doctype.email_account.email_account.EmailAccount.validate_smtp_conn"):
			out = mailsetup.apply(self.file.name)
			again = mailsetup.apply(self.file.name)  # repeatable
		self.assertEqual(out, again)
		self.assertNotIn(KEY, str(out))
		self.assertNotIn("ops@flexsourceltd.com", str(out))
		for role, name in mailsetup.ROLES.items():
			doc = frappe.get_doc("Email Account", name)
			self.assertEqual((doc.smtp_server, str(doc.smtp_port), doc.use_tls, doc.use_ssl, doc.enable_outgoing, doc.login_id, doc.always_use_account_email_id_as_sender),
			                 ("smtp-relay.gmail.com", "587", 1, 0, 1, "ops@flexsourceltd.com", 1))
			self.assertEqual(bool(doc.default_outgoing), role == mailsetup.DEFAULT_ROLE)
			self.assertEqual(mailsetup.sender(role), f"{role}@flexsourceltd.com")
		self.assertEqual(frappe.db.count("Email Account", {"email_account_name": ["in", list(mailsetup.ROLES.values())]}), 3)

	def test_the_sender_is_none_where_mail_is_not_set_up(self):
		self.assertIsNone(mailsetup.sender("alerts") if not frappe.db.exists("Email Account", mailsetup.ROLES["alerts"]) else None)
		self.assertIsNone(mailsetup.sender("nonsense"))

	def test_send_test_uses_the_roles_sender_and_reports_only_the_kind_of_failure(self):
		with patch("frappe.sendmail") as mail, patch.object(mailsetup, "sender", return_value="billing@flexsourceltd.com"):
			self.assertEqual(mailsetup.send_test("a@example.com", "billing")["sent"], True)
		self.assertEqual((mail.call_args.kwargs["recipients"], mail.call_args.kwargs["sender"], mail.call_args.kwargs["now"]),
		                 (["a@example.com"], "billing@flexsourceltd.com", True))
		with patch("frappe.sendmail", side_effect=frappe.OutgoingEmailError("login failed for ops@flexsourceltd.com")):
			out = mailsetup.send_test("a@example.com")
		self.assertEqual((out["sent"], out["error"], out["role"]), (False, "OutgoingEmailError", "noreply"))
		self.assertNotIn("ops@flexsourceltd.com", str(out))
		with self.assertRaises(frappe.ValidationError):
			mailsetup.send_test("a@example.com", "marketing")
