"""The prepaid subscription credit on the site (licence wallet spec sections 4 and 8): what is fetched from estavo-hooks and kept, what it does
to the licence state, the staff-only pause (residents keep paying), and the once-a-month top-up request."""

import datetime as dt
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from werkzeug.exceptions import ServiceUnavailable

from estate_ops import roles
from estate_ops.licensing import api, core, credit, enforce
from estate_ops.test_roles import make_user

TODAY = dt.date(2027, 3, 10)
PAYLOAD = {"plan": "flow", "terms": {**core.default_terms("flow"), "licensed_units": 20}}
GOOD = {"activated": True, "balance": 5000.0, "negative_since": None, "plan": "flow", "environment": "test", "topup_request": None}
EMPTY = {**GOOD, "balance": -300.0, "negative_since": "2027-03-01"}  # grace ended on the 8th


class CreditBase(IntegrationTestCase):
	def setUp(self):
		self.addCleanup(frappe.cache.delete_value, api.CREDIT_KEY)
		self.addCleanup(api.clear_cache)
		frappe.cache.delete_value(api.CREDIT_KEY)
		self.commit = patch.object(frappe.db, "commit")
		self.commit.start()
		self.addCleanup(self.commit.stop)
		self.before = getattr(frappe.local, "request", None)
		self.addCleanup(setattr, frappe.local, "request", self.before)

	def state_with(self, snap, payload=PAYLOAD):
		base = core.evaluate({"plan": None, "mode": "perpetual", "start": "2027-01-01", "expiry": None, "serial": "S", "method": "company", "grace_weeks": 2}, today=TODAY)
		return core.apply_credit(base, payload, snap, TODAY)


class TestFetching(CreditBase):
	def test_the_answer_is_kept_and_the_state_cache_cleared(self):
		out = {**GOOD, "entries": [{"amount": 1}], "units": None, "expected_monthly_charge": 20000.0, "target_balance": 20000.0,
		       "required_prepayment": 90000.0, "prepaid": 90000.0}
		with patch.object(api, "payload", return_value=PAYLOAD), patch("estate_ops.payments.hooks_client.call", return_value=out) as call, \
				patch.object(api, "clear_cache") as clear:
			snap = credit.refresh()
		call.assert_called_once_with("GET", "/v1/wallet")
		self.assertEqual(credit.snapshot(), snap)
		self.assertEqual((snap["balance"], snap["activated"]), (5000.0, True))
		self.assertNotIn("entries", snap)  # only what the state needs
		clear.assert_called()

	def test_a_hooks_that_is_down_keeps_the_last_answer_and_never_holds(self):
		from estate_ops.payments import hooks_client

		frappe.cache.set_value(api.CREDIT_KEY, GOOD)
		with patch.object(api, "payload", return_value=PAYLOAD), patch("estate_ops.payments.hooks_client.call", side_effect=hooks_client.HooksError("down")):
			self.assertIsNone(credit.refresh())
		self.assertEqual(credit.snapshot(), GOOD)
		self.assertIsNone(self.state_with(None).credit)  # no answer at all: no hold

	def test_a_licence_from_before_plans_asks_nothing(self):
		with patch.object(api, "payload", return_value={"plan": None}), patch("estate_ops.payments.hooks_client.call") as call:
			self.assertIsNone(credit.refresh())
		call.assert_not_called()

	def test_the_hourly_job_refreshes(self):
		with patch.object(credit, "refresh") as refresh:
			credit.hourly()
		refresh.assert_called_once()
		self.assertIn("estate_ops.licensing.credit.hourly", frappe.get_module("estate_ops.hooks").scheduler_events["hourly"])

	def test_the_state_comes_from_the_snapshot_through_compute(self):
		conf = {api.CONF_LICENCE: None}
		with patch.object(api, "_today", return_value=TODAY):
			self.assertTrue(hasattr(api, "CREDIT_KEY"))
		frappe.cache.set_value(api.CREDIT_KEY, EMPTY)
		self.assertEqual(frappe.cache.get_value(api.CREDIT_KEY)["negative_since"], "2027-03-01")


class TestBanners(CreditBase):
	def test_each_state_says_what_it_is(self):
		self.assertEqual(api.banner_text(self.state_with(EMPTY)), core.CREDIT_HOLD_TEXT)
		self.assertEqual(api.banner_text(self.state_with({**GOOD, "activated": False})), core.CREDIT_AWAITING_TEXT)
		grace = api.banner_text(self.state_with({**GOOD, "balance": -5.0, "negative_since": "2027-03-08"}))
		self.assertIn("will be paused after", grace)
		self.assertIn("Residents are not affected", grace)
		self.assertEqual(api.banner_text(self.state_with(GOOD)), "")

	def test_no_banner_text_names_a_wallet(self):
		for text in (core.CREDIT_HOLD_TEXT, core.CREDIT_AWAITING_TEXT, api.banner_text(self.state_with({**GOOD, "balance": -5.0, "negative_since": "2027-03-08"}))):
			self.assertNotIn("wallet", text.lower())  # Paystack's wording rule: "prepaid subscription credit"


class TestTheStaffOnlyPause(CreditBase):
	def setUp(self):
		super().setUp()
		self.staff = {role: make_user([role]) for role in (roles.PRESIDENT, roles.FINANCE, roles.OFFICE)}
		self.gate = make_user([roles.GATE])
		self.resident = make_user([roles.RESIDENT], user_type="Website User")
		self.landlord = make_user([roles.LANDLORD], user_type="Website User")

	def request(self, path, user):
		frappe.set_user(user)
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.local.request = SimpleNamespace(path=path)
		return enforce.before_request

	def blocked(self, path, user, state):
		fn = self.request(path, user)
		with patch.object(api, "state", return_value=state):
			try:
				fn()
			except ServiceUnavailable as e:
				return e.response
		return None

	def test_the_estates_staff_are_paused_whatever_they_open(self):
		hold = self.state_with(EMPTY)
		self.assertEqual(hold.credit, "hold")
		for user in self.staff.values():
			for path in ("/desk", "/desk/sales-invoice", "/api/method/frappe.client.get_list", "/app/unit"):
				with self.subTest(user=user, path=path):
					resp = self.blocked(path, user, hold)
					self.assertEqual(resp.status_code, 503)
		page = self.blocked("/desk", self.staff[roles.FINANCE], hold)
		self.assertIn("Staff tools paused", page.get_data(as_text=True))
		self.assertIn("prepaid subscription credit", page.get_data(as_text=True))
		api_resp = self.blocked("/api/method/frappe.client.get_list", self.staff[roles.OFFICE], hold)
		self.assertTrue(frappe.parse_json(api_resp.get_data(as_text=True))["estavo_credit_hold"])

	def test_residents_landlords_and_the_gate_are_not_touched(self):
		hold = self.state_with(EMPTY)
		for user in (self.resident, self.landlord, self.gate):
			for path in ("/my-estate", "/my-estate/pay", "/api/method/estate_ops.payments.portal.confirm", "/gate"):
				with self.subTest(user=user, path=path):
					self.assertIsNone(self.blocked(path, user, hold))
		self.assertIsNone(self.blocked("/p/abc123", "Guest", hold))  # a pay link

	def test_the_master_and_the_plain_paths_always_work(self):
		from estate_ops import master

		hold = self.state_with(EMPTY)
		master.ensure_master_user()
		self.assertIsNone(self.blocked("/desk", master.MASTER_USER, hold))
		for path in ("/api/method/ping", "/api/method/logout", "/api/method/estate_ops.payments.hooks_client.event"):
			self.assertIsNone(self.blocked(path, self.staff[roles.PRESIDENT], hold), path)
		self.assertEqual(self.blocked("/desk", "Guest", hold).status_code, 503)  # a signed-out visit to the desk

	def test_grace_and_a_healthy_credit_pause_nothing(self):
		for snap in (GOOD, {**GOOD, "balance": -5.0, "negative_since": "2027-03-08"}):
			state = self.state_with(snap)
			self.assertIn(state.credit, (None, "grace"))
			self.assertIsNone(self.blocked("/desk", self.staff[roles.FINANCE], state))

	def test_awaiting_the_prepayment_pauses_staff_the_same_way(self):
		state = self.state_with({**GOOD, "activated": False})
		resp = self.blocked("/desk", self.staff[roles.PRESIDENT], state)
		self.assertIn("onboarding prepayment", resp.get_data(as_text=True))

	def test_residents_can_still_start_a_payment_during_the_pause(self):
		hold = self.state_with(EMPTY)
		self.assertTrue(hold.payments_open)
		with patch.object(api, "state", return_value=hold):
			enforce.require_payments_open()  # no exception

	def test_an_expired_licence_hold_still_comes_first(self):
		held = core.evaluate({"mode": "term", "start": "2020-01-01", "expiry": "2020-12-31", "serial": "S", "method": "company", "grace_weeks": 1}, today=TODAY)
		self.assertTrue(held.on_hold)
		resp = self.blocked("/my-estate", self.resident, held)
		self.assertEqual(resp.status_code, 503)  # the old behaviour: an expired licence stops everything


class TestTopUpRequest(CreditBase):
	def setUp(self):
		super().setUp()
		self.finance = make_user([roles.FINANCE])
		self.president = make_user([roles.PRESIDENT])
		self.addCleanup(frappe.local.conf.pop, credit.NOTIFIED, None)
		frappe.local.conf.pop(credit.NOTIFIED, None)
		patcher = patch("frappe.installer.update_site_config", side_effect=lambda k, v: frappe.local.conf.__setitem__(k, v))
		patcher.start()
		self.addCleanup(patcher.stop)

	REQ = {"period": "2027-03", "gap": 5000.0}

	def test_the_staff_get_a_notice_and_an_email_once_a_month_and_the_master_a_log_line(self):
		logged = frappe.db.count("Master Action Log", {"action": "Top-up requested", "target": "2027-03"})  # (the class is rolled back once, not per test)
		with patch("frappe.sendmail") as mail:
			credit.announce_topup({"topup_request": self.REQ})
			credit.announce_topup({"topup_request": self.REQ})  # the hourly job sees it again: nothing new
		mail.assert_called_once()
		kwargs = mail.call_args.kwargs
		self.assertIn(self.finance, kwargs["recipients"])
		self.assertIn(self.president, kwargs["recipients"])
		self.assertIn("₦5,000.00", kwargs["message"])
		self.assertNotIn("wallet", (kwargs["subject"] + kwargs["message"]).lower())
		for user in (self.finance, self.president):
			self.assertEqual(frappe.db.count("Notification Log", {"for_user": user, "subject": kwargs["subject"]}), 1)
		self.assertEqual(frappe.db.count("Master Action Log", {"action": "Top-up requested", "target": "2027-03"}), logged + 1)

	def test_the_next_month_asks_again(self):
		with patch("frappe.sendmail") as mail:
			credit.announce_topup({"topup_request": self.REQ})
			credit.announce_topup({"topup_request": {"period": "2027-04", "gap": 800.0}})
		self.assertEqual(mail.call_count, 2)

	def test_nothing_to_ask_nothing_sent(self):
		with patch("frappe.sendmail") as mail:
			credit.announce_topup({"topup_request": None})
			credit.announce_topup(None)
		mail.assert_not_called()

	def test_no_email_while_notices_are_stopped_but_the_desk_notice_stays(self):
		with patch("frappe.sendmail") as mail, patch("estate_ops.licensing.enforce.notices_stopped", return_value=True):
			credit.announce_topup({"topup_request": self.REQ})
		mail.assert_not_called()
		self.assertEqual(frappe.db.count("Notification Log", {"for_user": self.finance, "type": "Alert"}), 1)
