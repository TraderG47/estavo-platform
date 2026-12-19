"""Placeholder resident emails (@residents.invalid) must never be queued or
suggested."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops import email_filter

PLACEHOLDER = "no.email.family@residents.invalid"


def _queued_to(address):
	"""Email Queue rows that reference `address` as a recipient."""
	return frappe.db.sql(
		"""select q.name, q.status from `tabEmail Queue` q
		join `tabEmail Queue Recipient` r on r.parent = q.name
		where r.recipient = %s""",
		address,
	)


class TestPlaceholderDetection(IntegrationTestCase):
	def test_domain_match_is_case_insensitive_and_handles_display_names(self):
		for addr in (PLACEHOLDER, PLACEHOLDER.upper(), f"Some Family <{PLACEHOLDER}>"):
			self.assertTrue(email_filter.is_placeholder_email(addr), addr)

	def test_the_default_domain_is_one_frappe_accepts_and_the_old_one_is_still_recognised(self):
		"""Outside tests this Frappe refuses a User on the reserved .invalid domain, so new placeholders use .example."""
		from estate_ops.portal import website_users

		self.assertEqual(website_users._resident_email_domain("No Such Customer"), "residents.example")
		for addr in ("a.family@residents.example", "a.family@residents.invalid", "master@estavo.example"):
			self.assertTrue(email_filter.is_placeholder_email(addr), addr)

	def test_real_addresses_are_not_placeholders(self):
		for addr in ("real@example.com", "residents.invalid@example.com", "x@notresidents.invalid.example", ""):
			self.assertFalse(email_filter.is_placeholder_email(addr), addr)

	def test_user_flagged_placeholder_on_custom_domain(self):
		addr = f"flagged.{frappe.generate_hash(length=6)}@residents.kingsbay-custom.example"
		frappe.get_doc(
			{
				"doctype": "User",
				"email": addr,
				"first_name": "Flagged",
				"send_welcome_email": 0,
				"user_type": "Website User",
				"is_placeholder_email": 1,
			}
		).insert(ignore_permissions=True)
		self.assertTrue(email_filter.is_placeholder_email(addr))

	def tearDown(self):
		frappe.db.rollback()


class TestPlaceholderNeverQueued(IntegrationTestCase):
	def setUp(self):
		self.marker = frappe.generate_hash(length=8)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def _contact(self, *emails):
		return frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": f"Placeholder{self.marker}",
				"email_ids": [{"email_id": e, "is_primary": int(i == 0)} for i, e in enumerate(emails)],
			}
		).insert(ignore_permissions=True)

	def test_email_to_placeholder_only_contact_is_never_queued(self):
		contact = self._contact(PLACEHOLDER)
		with patch.object(email_filter, "_logger") as logger:
			result = frappe.sendmail(
				recipients=[contact.email_id], subject=f"hello {self.marker}", message="body", now=False
			)
		self.assertFalse(result)  # nothing queued at all
		self.assertEqual(_queued_to(PLACEHOLDER), ())
		self.assertFalse(frappe.db.exists("Email Queue", {"message_id": ["like", f"%{self.marker}%"]}))
		logger.return_value.info.assert_called()  # ...and it was logged

	def test_dropped_placeholder_is_written_to_the_real_log_file(self):
		"""Not mocked: frappe.logger() defaults to ERROR level, which used to
		swallow the INFO line."""
		addr = f"logged.{self.marker}@residents.invalid"
		frappe.sendmail(recipients=[addr], subject="log check", message="body", now=False)
		logger = email_filter._logger()
		for handler in logger.handlers:
			handler.flush()
		path = next(h.baseFilename for h in logger.handlers if hasattr(h, "baseFilename"))
		with open(path) as f:
			self.assertIn(addr, f.read())

	def test_placeholder_stripped_from_mixed_recipients_cc_and_bcc(self):
		real = f"real.{self.marker}@example.com"
		frappe.sendmail(
			recipients=[PLACEHOLDER, real],
			cc=[PLACEHOLDER.replace("no.email", "cc.person")],
			bcc=[PLACEHOLDER.replace("no.email", "bcc.person")],
			subject=f"mixed {self.marker}",
			message="body",
			now=False,
		)
		self.assertEqual(len(_queued_to(real)), 1)
		for addr in (PLACEHOLDER, "cc.person.family@residents.invalid", "bcc.person.family@residents.invalid"):
			self.assertEqual(_queued_to(addr), (), addr)

	def test_direct_email_queue_insert_is_stripped_too(self):
		from frappe.email.doctype.email_queue.email_queue import EmailQueue

		real = f"direct.{self.marker}@example.com"
		q = EmailQueue.new(
			{
				"sender": "portal@example.com",
				"recipients": [PLACEHOLDER, real],
				"message": "Subject: direct\n\nbody",
				"unsubscribe_params": {},
			},
			ignore_permissions=True,
		)
		self.assertEqual([r.recipient for r in q.recipients], [real])
		self.assertEqual(_queued_to(PLACEHOLDER), ())

	def test_autocomplete_never_suggests_placeholders(self):
		self._contact(PLACEHOLDER)
		self._contact(f"both.{self.marker}@residents.invalid", f"both.{self.marker}@example.com")
		frappe.set_user("Administrator")
		values = [r["value"] for r in email_filter.get_contact_list(txt=self.marker)]
		self.assertNotIn(PLACEHOLDER, values)
		self.assertFalse([v for v in values if v.endswith("@residents.invalid")])
		self.assertIn(f"both.{self.marker}@example.com", values)  # real address of the same contact stays
