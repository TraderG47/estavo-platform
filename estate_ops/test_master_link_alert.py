"""Master links are for people: a link works once, and every use raises the break-glass alert, whatever the reason text or the source address says (the automated checks
no longer use links; nothing may exempt them either)."""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops import master


class TestMasterLinkAlert(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(setattr, frappe.local, "login_manager", getattr(frappe.local, "login_manager", None))
		frappe.local.login_manager = SimpleNamespace(login_as=MagicMock())
		self.alert = MagicMock()
		from estate_ops import channel

		for target in (patch.object(master, "break_glass_alert", self.alert), patch.object(master, "bind_operator"), patch.object(master, "ensure_master_user"),
		               patch.object(frappe.db, "commit"), patch.object(channel, "enforcing", return_value=False)):
			target.start()
			self.addCleanup(target.stop)

	def use(self, nonce, reason):
		payload = {"nonce": nonce, "reason": reason, "aud": frappe.local.site, "kid": "k"}
		with patch.object(master, "_verify", return_value=payload):
			frappe.local.response = frappe._dict()
			master.enter("token")
		return dict(frappe.local.response)

	def test_a_link_works_once_and_the_second_use_is_refused(self):
		first = self.use("nonce-once", "a person needs in")
		self.assertEqual(first.get("location"), "/desk")
		second = self.use("nonce-once", "a person needs in")
		self.assertEqual((second.get("http_status_code"), second.get("message")), (404, "Not found"))
		self.assertEqual(self.alert.call_count, 1)

	def test_every_use_raises_the_alert_whatever_the_reason_says(self):
		for n, reason in enumerate(("check_stack.sh", "clickthrough.sh", "routine check", "a person needs in")):
			self.use(f"nonce-alert-{n}", reason)
		self.assertEqual(self.alert.call_count, 4)
