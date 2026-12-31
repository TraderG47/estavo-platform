"""NETAVO release 1b: webhooks forwarded by estavo-hooks (signature, dedupe, hold.applied/failed, service.restored, client.updated), resident notices, terminate as an Approval Request, and the one
"your current balance" message when notifications are first switched on."""
import hashlib
import hmac
import json
import time
from unittest.mock import patch

import frappe

from estate_ops import approvals
from estate_ops.netavo import notices, service, webhook
from estate_ops.netavo.test_netavo import Base
from estate_ops.utils.role_users import make_user

TOKEN = "site-token-for-tests"


def forward(payload: dict, token=TOKEN, ts=None, replay=""):
	raw = json.dumps(payload).encode()
	ts = str(int(time.time()) if ts is None else ts)
	sig = hmac.new(token.encode(), f"{ts}.netavo.".encode() + raw, hashlib.sha256).hexdigest()
	return raw, ts, sig, replay


class WebhookBase(Base):
	def setUp(self):
		super().setUp()
		p = patch.dict(frappe.conf, {"estavo_hooks_token": TOKEN})
		p.start()
		self.addCleanup(p.stop)
		self.link_name = self.link()
		self.n = 0
		self.alerts = []
		for target in (patch.object(webhook, "alert", side_effect=lambda c, s, d: self.alerts.append(s)),):
			target.start()
			self.addCleanup(target.stop)

	def ev(self, kind, data=None, **kw):
		self.n += 1
		payload = {"event_id": f"evt_{self.n}_{frappe.generate_hash(length=6)}", "type": kind, "contract_version": "1.0.1", "data": data or {}, **kw}
		return webhook.handle(*forward(payload)), payload

	def placed(self):
		return frappe.get_doc("ISP Hold", self.hold()["hold"])


class TestSignatureAndDedupe(WebhookBase):
	def test_an_unsigned_or_wrongly_signed_or_stale_forward_is_a_404_and_stores_nothing(self):
		payload = {"event_id": "evt_x", "type": "hold.applied", "data": {}}
		for args in (forward(payload, token="wrong"), forward(payload, ts=int(time.time()) - 400), (b"{}", "", "", "")):
			self.assertEqual(webhook.handle(*args)[0], 404)
		self.assertFalse(frappe.db.exists("ISP Event", "evt_x"))

	def test_the_same_event_is_acted_on_once(self):
		hold = self.placed()
		args = forward({"event_id": "evt_dup", "type": "hold.applied", "client_reference": hold.name, "data": {}})
		self.assertEqual(webhook.handle(*args), (200, "ok"))
		self.assertEqual(webhook.handle(*args), (200, "duplicate"))
		self.assertEqual(frappe.db.count("ISP Event", {"event_id": "evt_dup"}), 1)

	def test_an_event_that_fails_is_recorded_undone_answered_500_and_run_again_on_the_retry(self):
		hold = self.placed()
		args = forward({"event_id": "evt_fail", "type": "hold.applied", "client_reference": hold.name, "data": {}})

		def half_done_then_boom(payload, data):
			frappe.db.set_value("ISP Hold", hold.name, "problem", "half done")
			raise RuntimeError("boom")

		with patch.dict(webhook.HANDLERS, {"hold.applied": half_done_then_boom}):
			self.assertEqual(webhook.handle(*args)[0], 500)
		self.assertEqual(frappe.db.get_value("ISP Event", "evt_fail", "status"), "Failed")
		self.assertIn("boom", frappe.db.get_value("ISP Event", "evt_fail", "note"))
		self.assertEqual(frappe.db.get_value("ISP Hold", hold.name, ["problem", "network_applied_on"]), ("", None))  # the half-done work was undone, the hold is still there
		self.assertEqual(webhook.handle(*args), (200, "ok"))  # the retry runs the real handler
		self.assertEqual(frappe.db.get_value("ISP Event", "evt_fail", "status"), "Processed")
		self.assertTrue(frappe.db.get_value("ISP Hold", hold.name, "network_applied_on"))

	def test_an_unknown_event_is_kept_and_ignored(self):
		(code, _), p = self.ev("outage.started")
		self.assertEqual((code, frappe.db.get_value("ISP Event", p["event_id"], "status")), (200, "Ignored"))

	def test_the_inbox_cannot_be_deleted(self):
		(_, _x), p = self.ev("outage.started")
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc("ISP Event", p["event_id"], ignore_permissions=True, force=True)


class TestAppliedAndFailed(WebhookBase):
	def told(self):
		sent = []
		p = patch("estate_ops.whatsapp.notify.send", side_effect=lambda key, company, contact, params, **kw: sent.append((key, contact)) or {"whatsapp": "none", "email": "sent"})
		p.start()
		self.addCleanup(p.stop)
		for target in (patch("estate_ops.whatsapp.notify.enabled", return_value=True), patch.object(notices, "_household", return_value=[("contact-1", None)])):
			target.start()
			self.addCleanup(target.stop)
		return sent

	def test_the_resident_is_told_it_is_off_only_after_the_network_applies_it(self):
		sent = self.told()
		hold = self.placed()
		self.assertEqual((sent, notices.resident_notice(self.unit.name)), ([], None))  # accepted by NETAVO, not applied: nothing is said
		self.ev("hold.applied", {}, client_reference=hold.name)
		hold.reload()
		self.assertTrue(hold.network_applied_on and hold.placed_notice_on)
		self.assertEqual(sent, [(notices.OFF_KEY, "contact-1")])
		note = notices.resident_notice(self.unit.name)
		self.assertEqual(note["kind"], "off")
		self.assertIn("paused by the Estate Office because of unpaid estate dues", note["text"])

	def test_a_failed_placing_alerts_the_estate_and_tells_the_resident_nothing(self):
		sent = self.told()
		hold = self.placed()
		self.ev("hold.failed", {"failure_reason": "BRAS unreachable"}, client_reference=hold.name)
		hold.reload()
		self.assertEqual((sent, hold.network_state, bool(hold.placed_notice_on)), ([], "failed", False))
		self.assertEqual(len(self.alerts), 1)
		self.assertIsNone(notices.resident_notice(self.unit.name))

	def test_a_message_waits_while_notifications_are_off_and_goes_when_they_are_on(self):
		hold = self.placed()
		with patch("estate_ops.whatsapp.notify.enabled", return_value=False):
			self.ev("hold.applied", {}, client_reference=hold.name)
			self.assertFalse(frappe.db.get_value("ISP Hold", hold.name, "placed_notice_on"))
			self.assertEqual(notices.send_pending(self.company)["held"], 1)
		sent = self.told()
		self.assertEqual(notices.send_pending(self.company)["off"], 1)
		self.assertEqual(len(sent), 1)

	def test_a_release_is_confirmed_by_the_network_and_a_failed_release_is_recorded_not_told(self):
		sent = self.told()
		hold = self.placed()
		self.ev("hold.applied", {}, client_reference=hold.name)
		service.release_hold(hold.name, "paid in full")
		self.ev("hold.applied", {}, client_reference=hold.name)
		self.assertEqual(frappe.db.get_value("ISP Hold", hold.name, "release_network"), "Applied")
		self.ev("hold.failed", {}, client_reference=hold.name)
		self.assertEqual(frappe.db.get_value("ISP Hold", hold.name, "release_network"), "Not yet applied")
		self.assertEqual((frappe.db.get_value("ISP Hold", hold.name, "state"), len(sent), self.alerts), ("Released", 1, []))  # only the "off" message; no alert for a release

	def test_back_only_on_service_restored_with_the_service_really_on(self):
		sent = self.told()
		hold = self.placed()
		self.ev("hold.applied", {}, client_reference=hold.name)
		service.release_hold(hold.name, "paid in full")
		self.ev("hold.released", {"release_trigger": "client"}, client_reference=hold.name)
		self.assertEqual(len(sent), 1)  # releasing is not restoring
		self.ev("service.restored", {"service_id": "svc-1", "effective_status": "suspended", "suspension_reasons": [{"source": "billing"}]})
		self.assertEqual(len(sent), 1)  # still off for the provider's bill: no "back" notice
		self.assertEqual(notices.resident_notice(self.unit.name)["kind"], "isp")
		self.assertIn("Please pay your provider directly", notices.resident_notice(self.unit.name)["text"])
		self.ev("service.restored", {"service_id": "svc-1", "effective_status": "active", "status": "active", "suspension_reasons": []})
		self.assertEqual([k for k, _c in sent], [notices.OFF_KEY, notices.BACK_KEY])
		self.assertIsNone(notices.resident_notice(self.unit.name))
		self.ev("service.restored", {"service_id": "svc-1", "effective_status": "active", "suspension_reasons": []})
		self.assertEqual(len(sent), 2)  # never twice


class TestOtherEvents(WebhookBase):
	def test_a_hold_ended_by_netavo_staff_is_no_longer_estavos(self):
		hold = self.placed()
		self.ev("hold.released", {"release_trigger": "staff"}, client_reference=hold.name)
		hold.reload()
		self.assertEqual(hold.state, "Released")
		self.assertTrue(hold.not_ours_since)

	def test_a_scope_change_matches_kind_and_code_together(self):
		frappe.db.set_value("ISP Service Link", self.link_name, {"estate_code": "A", "area_code": "B7"})
		self.ev("client.updated", {"changes": [{"field": "data_scope", "removed": [{"kind": "block", "code": "A", "name": "x"}]}]})
		self.assertEqual(frappe.db.get_value("ISP Service Link", self.link_name, "out_of_scope"), 0)  # block A is not estate A
		self.ev("client.updated", {"changes": [{"field": "data_scope", "removed": [{"kind": "block", "code": "B7", "name": "x"}]}]})
		self.assertEqual(frappe.db.get_value("ISP Service Link", self.link_name, "out_of_scope"), 1)
		self.assertEqual(len(self.alerts), 1)
		self.ev("client.updated", {"changes": [{"field": "data_scope", "added": [{"kind": "block", "code": "B7", "name": "x"}]}]})
		self.assertEqual(frappe.db.get_value("ISP Service Link", self.link_name, "out_of_scope"), 0)

	def test_a_client_the_isp_deactivates_stops_new_holds_but_not_releases(self):
		hold = self.placed()
		self.ev("client.updated", {"changes": [{"field": "active", "old": True, "new": False}]})
		with self.assertRaisesRegex(frappe.ValidationError, "deactivated"):
			self.hold(unit=self.unit.name)
		service.release_hold(hold.name, "paid in full")  # a release still goes through
		self.ev("client.updated", {"changes": [{"field": "active", "old": False, "new": True}]})
		self.assertIsNone(frappe.db.get_default(service.CLIENT_DEACTIVATED) or None)

	def test_changed_settings_are_alerted(self):
		self.ev("client.updated", {"changes": [{"field": "collection_mode", "old": "none", "new": "shared"}]})
		self.assertEqual(len(self.alerts), 1)

	def test_the_end_of_a_service_closes_the_link_and_its_holds_and_a_changed_customer_is_flagged(self):
		hold = self.placed()
		self.ev("service.customer_changed", {"service_id": "svc-1"})
		self.assertEqual(frappe.db.get_value("ISP Service Link", self.link_name, "needs_review"), 1)
		self.ev("service.ended", {"service_id": "svc-1"})
		self.assertEqual((frappe.db.get_value("ISP Service Link", self.link_name, "active"), frappe.db.get_value("ISP Hold", hold.name, "state")), (0, "Released"))

	def test_a_hold_whose_answer_was_lost_becomes_active_when_the_network_confirms_it(self):
		hold = self.placed()
		frappe.db.set_value("ISP Hold", hold.name, "state", "Pending")
		self.ev("hold.applied", {}, client_reference=hold.name, hold_id="h-1")
		self.assertEqual(frappe.db.get_value("ISP Hold", hold.name, "state"), "Active")


class TestTerminate(Base):
	def setUp(self):
		super().setUp()
		self.link_name = self.link()
		self.president = make_user("Estate President")
		self.admin = make_user("Estate Administrator")
		sole = patch.object(approvals, "_sole_president", return_value=True)  # the test site may hold other Presidents: this President is the estate's only one
		sole.start()
		self.addCleanup(sole.stop)
		frappe.set_user(self.president)

	def ask(self):
		return service.place_hold(unit=self.unit.name, hold_type="terminate", mode="full_suspend", reason_code="legal", reason="Court order for the unit, attached", attachment="/private/files/decision.pdf")

	def test_a_termination_waits_for_approval_and_sends_nothing_to_netavo(self):
		out = self.ask()
		self.assertEqual((out["state"], frappe.db.get_value("ISP Hold", out["hold"], "state")), ("Awaiting Approval", "Awaiting Approval"))
		self.assertEqual(self.mock.holds, {})
		req = frappe.get_doc("Approval Request", out["pending"])
		self.assertEqual((req.kind, req.status, req.requested_by), (approvals.TERMINATE, "Pending", self.president))
		self.assertEqual(frappe.db.get_value("ISP Hold", out["hold"], "attachment"), "/private/files/decision.pdf")
		with self.assertRaisesRegex(frappe.ValidationError, "waiting for approval"):
			self.ask()  # one at a time

	def test_nobody_approves_their_own_and_a_sole_president_is_approved_by_an_administrator_with_a_reason(self):
		out = self.ask()
		with self.assertRaises(frappe.PermissionError):
			approvals.approve(out["pending"], "ok")
		frappe.set_user(self.admin)
		with self.assertRaisesRegex(frappe.ValidationError, "reason"):
			approvals.approve(out["pending"], "")
		self.assertEqual(approvals.approve(out["pending"], "The President is the one asking; decision attached"), "Applied")
		hold = frappe.get_doc("ISP Hold", out["hold"])
		self.assertEqual((hold.state, hold.hold_type, bool(hold.hold_id)), ("Active", "terminate", True))
		self.assertEqual(self.mock.holds[hold.hold_id]["type"], "terminate")

	def test_another_president_approves_without_a_reason(self):
		out = self.ask()
		second = make_user("Estate President")
		frappe.set_user(second)
		with patch.object(approvals, "_sole_president", return_value=False):
			self.assertEqual(approvals.approve(out["pending"], ""), "Applied")
		self.assertEqual(frappe.db.get_value("ISP Hold", out["hold"], "state"), "Active")

	def test_a_rejected_termination_is_never_sent(self):
		out = self.ask()
		frappe.set_user(self.admin)
		approvals.reject(out["pending"], "Not without the court's paper")
		hold = frappe.get_doc("ISP Hold", out["hold"])
		self.assertEqual((hold.state, self.mock.holds), ("Refused", {}))
		self.assertIn("rejected", hold.problem)

	def test_a_paused_estate_cannot_have_a_termination_approved(self):
		out = self.ask()
		frappe.set_user(self.admin)
		with patch.dict(frappe.conf, {"netavo_paused": 1}), self.assertRaisesRegex(frappe.ValidationError, "paused"):
			approvals.approve(out["pending"], "The President is the one asking; decision attached")
		self.assertEqual(frappe.db.get_value("Approval Request", out["pending"], "status"), "Pending")
		self.assertEqual(frappe.db.get_value("ISP Hold", out["hold"], "state"), "Awaiting Approval")


class TestBalanceCatchup(Base):
	def test_each_household_gets_one_balance_message_and_never_a_second(self):
		from estate_ops.whatsapp import balance_catchup

		sent = []
		with patch.object(balance_catchup, "households", return_value=["Cust-1", "Cust-2"]), patch.object(balance_catchup, "owed", side_effect=lambda c: 1500.0 if c == "Cust-1" else 0.0), \
		     patch("estate_ops.portal.paylink.pay_url", return_value="https://x/pay"), patch("estate_ops.whatsapp.notify.billing_recipients", side_effect=lambda c: [(f"contact-{c}", self.company)]), \
		     patch("estate_ops.whatsapp.notify.send", side_effect=lambda key, company, contact, params, **kw: sent.append((key, contact, kw["email_body"], kw["dedupe_days"])) or {"email": "sent"}):
			out = balance_catchup.send_all(self.company)
		self.assertEqual(out, {"households": 2, "sent": 2})
		self.assertIn("1,500", sent[0][2])
		self.assertIn("Pay now", sent[0][2])
		self.assertIn("nothing", sent[1][2])
		self.assertTrue(all(k == "current_balance" and d >= 365 for k, _c, _b, d in sent))  # the log is the memory: dedupe for years

	def test_it_is_triggered_only_by_switching_notifications_on(self):
		from estate_ops.whatsapp import balance_catchup

		class Doc(dict):
			name = "Estate"

			def get_doc_before_save(self):
				return self.before

		def doc(before, now):
			d = Doc(notifications_enabled=now)
			d.before = Doc(notifications_enabled=before)
			return d

		frappe.flags.in_test = False
		try:
			with patch("frappe.enqueue") as enqueue:
				balance_catchup.on_settings_update(doc(0, 1))
				balance_catchup.on_settings_update(doc(1, 1))
				balance_catchup.on_settings_update(doc(1, 0))
		finally:
			frappe.flags.in_test = True
		self.assertEqual(enqueue.call_count, 1)
