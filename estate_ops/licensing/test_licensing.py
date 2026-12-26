"""The licence on a site (spec 9.4): hold, cut-off, notices, jobs, the gate, the Subscription page.
The signing and the schedule are tested without a bench in ops/tests/test_licence_core.py."""

import datetime as dt
import json
from unittest.mock import patch

import frappe
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from frappe.tests import IntegrationTestCase
from werkzeug.exceptions import ServiceUnavailable

from estate_ops.licensing import api, core, enforce, jobs, keys, scheduler


def st(status, **kw):
	base = dict(valid=True, serial="L-T", method="company", mode="term", start=dt.date(2027, 1, 1),
	            expiry=dt.date(2027, 12, 31), grace_weeks=2, cutoff_on=dt.date(2027, 12, 24),
	            grace_until=dt.date(2028, 1, 14), hold_from=dt.date(2028, 1, 15), days_left=10)
	base.update(kw)
	return core.State(status=status, **base)


class FakeRequest:
	def __init__(self, path):
		self.path = path


class LicenceTestCase(IntegrationTestCase):
	def set_state(self, state):
		p = patch.object(api, "state", return_value=state)
		p.start()
		self.addCleanup(p.stop)

	def request(self, path, user="Guest"):
		frappe.set_user(user)
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.local.request = FakeRequest(path)
		self.addCleanup(lambda: setattr(frappe.local, "request", None))
		frappe.flags.mute_emails = False
		self.addCleanup(setattr, frappe.flags, "mute_emails", False)


class TestHold(LicenceTestCase):
	def refused(self, path, user="Guest"):
		self.request(path, user)
		with self.assertRaises(ServiceUnavailable) as cm:
			enforce.before_request()
		return cm.exception.response

	def test_hold_texts_are_exact(self):
		self.assertEqual(core.HOLD_TEXT_DESK, "ESTAVO licence expired. Contact Flexsource for ESTAVO renewal.")
		self.assertEqual(core.HOLD_TEXT_RESIDENT, "This service is temporarily unavailable. Please contact your estate management.")

	def test_desk_user_sees_the_desk_text_even_a_system_manager(self):
		self.set_state(st("hold"))
		resp = self.refused("/app/sales-invoice", "Administrator")
		self.assertEqual(resp.status_code, 503)
		self.assertIn(core.HOLD_TEXT_DESK, resp.get_data(as_text=True))
		resp = self.refused("/api/method/frappe.client.get_list", "Administrator")
		self.assertEqual(json.loads(resp.get_data())["message"], core.HOLD_TEXT_DESK)

	def test_residents_and_visitors_are_not_affected_by_a_hold(self):
		"""26 Dec (Gabriel): a lapsed licence leaves residents exactly as an empty credit does: they sign in, see their bills, pay and get receipts."""
		self.set_state(st("hold"))
		for path in ("/my-estate", "/login", "/p/abc", "/api/method/estate_ops.payments.portal.start"):
			with self.subTest(path=path):
				self.request(path)
				enforce.before_request()  # no exception
				self.assertTrue(frappe.flags.mute_emails)  # notices stay stopped, the receipt excepted

	def test_the_estates_staff_are_paused_on_a_hold(self):
		self.set_state(st("hold"))
		for path in ("/app/sales-invoice", "/desk", "/api/method/frappe.client.get_list"):
			with self.subTest(path=path):
				self.assertEqual(self.refused(path, "Administrator").status_code, 503)
		self.assertEqual(self.refused("/app/home").status_code, 503)  # a signed-out visitor to the desk

	def test_webhooks_and_gate_answer_on_hold(self):
		self.set_state(st("hold"))
		for path in ("/api/method/estate_ops.payments.hooks_client.event", "/gate", "/gate/", "/api/method/ping"):
			with self.subTest(path=path):
				self.request(path)
				enforce.before_request()  # no exception
				self.assertTrue(frappe.flags.mute_emails)

	def test_lookalike_paths_are_refused(self):
		self.set_state(st("hold"))
		for path in ("/api/method/estate_ops.payments.paystack.webhook_x", "/gateway", "/api/method/estate_ops.access.gate.check_in_x",
		             "/api/method/estate_ops.access.gate._find"):
			with self.subTest(path=path):
				self.refused(path, "Administrator")

	def test_not_on_hold_nothing_is_refused(self):
		for status in ("active", "warning", "cutoff", "grace"):
			with self.subTest(status=status):
				self.set_state(st(status))
				self.request("/app/home", "Administrator")
				enforce.before_request()


class TestPaymentsAndNotices(LicenceTestCase):
	def test_payment_cut_off(self):
		"""26 Dec (Gabriel): the licence never closes residents' online payment, in any stage."""
		for status in ("active", "warning", "cutoff", "grace", "hold"):
			with self.subTest(status=status):
				self.set_state(st(status))
				enforce.require_payments_open()  # no exception

	def test_invalid_licence_leaves_payments_open(self):
		self.set_state(core.evaluate(None, today=dt.date(2027, 3, 1), invalid_since=dt.date(2027, 3, 1)))
		self.assertTrue(enforce.payments_open())

	def test_email_queued_on_hold_is_never_sent(self):
		self.set_state(st("hold"))
		doc = frappe._dict(status="Not Sent")
		enforce.email_queue_before_insert(doc)
		self.assertEqual(doc.status, "Error")

	def test_whatsapp_refuses_on_hold(self):
		from estate_ops.whatsapp import client

		self.set_state(st("hold"))
		with self.assertRaises(enforce.ServiceOnHold):
			client._guard("2348000000000", reply=True)

	def test_jobs_on_hold(self):
		self.set_state(st("hold"))
		self.assertFalse(scheduler.skipped_on_hold("estate_ops.billing.monthly.run_for_enabled_estates"))
		self.assertFalse(scheduler.skipped_on_hold("estate_ops.payments.jobs.retry_unposted"))
		self.assertTrue(scheduler.skipped_on_hold("estate_ops.whatsapp.notify.send_payment_reminders"))
		self.assertTrue(scheduler.skipped_on_hold("estate_ops.billing.reminders.run_daily"))
		self.assertFalse(scheduler.skipped_on_hold("frappe.email.queue.flush"))

	def test_skipped_job_does_not_run(self):
		self.set_state(st("hold"))
		job = frappe.get_doc({"doctype": "Scheduled Job Type", "method": "estate_ops.billing.reminders.run_daily", "frequency": "Daily"})
		self.assertIsInstance(job, scheduler.LicensedScheduledJobType)
		with patch("frappe.get_attr") as get_attr, patch.object(job, "db_set"), patch.object(frappe.db, "commit"):
			job.execute()
		# the job's own method is never loaded (Frappe may look up unrelated hooks while it saves, which says nothing about the job)
		self.assertNotIn(job.method, [c.args[0] for c in get_attr.call_args_list if c.args])


class TestWarnings(LicenceTestCase):
	def test_warnings_once_each(self):
		sent = []
		with patch.object(jobs, "send_warning", side_effect=lambda s, d: sent.append(d)), \
				patch.object(api, "clear_cache"), patch.object(jobs, "update_site_config") as upd:
			conf = {}
			upd.side_effect = lambda k, v: conf.__setitem__(k, v)
			with patch("frappe.get_site_config", side_effect=lambda: conf):
				for left in (40, 30, 29, 14, 13, 7, 6, 1, 0):
					p = patch.object(api, "state", return_value=st("warning", days_left=left))
					p.start()
					jobs.daily()
					p.stop()
		self.assertEqual(sent, [30, 14, 7, 1])

	def test_warning_text(self):
		subject, body = jobs.warning_text(st("cutoff", days_left=7), 7)
		self.assertIn("expires on", subject)
		self.assertFalse(any("closed" in line for line in body))
		self.assertTrue(any("Residents are not affected" in line for line in body))
		self.assertEqual(body[-1], "Contact Flexsource for ESTAVO renewal.")


class TestSiteLicence(LicenceTestCase):
	"""A real licence in the site config, signed by a key the test adds."""

	def setUp(self):
		self.key = Ed25519PrivateKey.generate()
		p = patch.dict(keys.PUBLIC_KEYS, {"test-key": core.public_key_b64(self.key)})
		p.start()
		self.addCleanup(p.stop)
		self.conf = {}
		for target, fn in (("frappe.get_site_config", lambda: self.conf),
		                   ("frappe.installer.update_site_config", lambda k, v: self.conf.__setitem__(k, v))):
			q = patch(target, side_effect=fn)
			q.start()
			self.addCleanup(q.stop)
		api.clear_cache()
		self.addCleanup(api.clear_cache)

	def licence(self, **kw):
		today = api._today()
		payload = {"v": 1, "kid": "test-key", "serial": "L-1", "tenant": "t", "site": frappe.local.site, "short_code": "TST",
		           "method": "company", "mode": "term", "start": today.isoformat(),
		           "expiry": core.add_years(today, 1).isoformat(), "grace_weeks": 2,
		           "issued_at": "2027-01-01T00:00:00Z", "issuer": "test"}
		payload.update(kw)
		return core.sign(payload, self.key)

	def test_genuine_licence_is_active(self):
		self.conf[api.CONF_LICENCE] = self.licence()
		s = api._compute(api._today())
		self.assertEqual((s.status, s.valid), ("active", True))
		self.assertEqual(self.conf[api.CONF_LAST_GRACE], 2)

	def test_edited_or_copied_licence_alerts_and_starts_grace(self):
		for doc in (dict(self.licence(), payload=dict(self.licence()["payload"], expiry="2099-12-31")),
		            self.licence(site="another.example.com")):
			with self.subTest(), patch.object(api, "_alert_flexsource") as alert:
				self.conf.clear()
				self.conf[api.CONF_LICENCE] = doc
				s = api._compute(api._today())
				self.assertEqual((s.status, s.valid), ("grace", False))
				alert.assert_called_once()
				self.assertEqual(self.conf[api.CONF_INVALID_SINCE], api._today().isoformat())
				api._compute(api._today())
				alert.assert_called_once()  # once, not on every request

	def test_renewal_clears_the_invalid_clock(self):
		self.conf[api.CONF_INVALID_SINCE] = "2027-01-01"
		self.conf[api.CONF_LICENCE] = self.licence()
		self.assertEqual(api._compute(api._today()).status, "active")
		self.assertIsNone(self.conf[api.CONF_INVALID_SINCE])

	def test_subscription_page_never_shows_the_licence_document(self):
		self.conf[api.CONF_LICENCE] = self.licence()
		out = api.get_status()
		self.assertNotIn("sig", json.dumps(out))
		self.assertNotIn("serial", out)
		self.assertEqual(out["mode"], "term")

	def test_licence_is_not_in_the_database(self):
		"""An Estate Administrator cannot change the licence through desk, REST or the database: it is not stored there."""
		self.assertFalse(frappe.db.sql("select 1 from tabSingles where field like %s limit 1", "%licence%"))
		self.assertFalse(frappe.db.exists("DocType", {"name": ["like", "%Licence%"]}))


class TestTheGateOnHold(LicenceTestCase):
	"""26 Dec (Gabriel): on a licence hold the gate keeps verifying the codes already issued and logging entries, because residents' security
	is not part of the pressure. Issuing new codes, the staff tools and the notices stay blocked."""

	GATE_METHODS = ("gate_options", "lookup", "check_in", "exit_check", "record_departure")

	def refused(self, path, user="Guest"):
		self.request(path, user)
		with self.assertRaises(ServiceUnavailable) as cm:
			enforce.before_request()
		return cm.exception.response

	def test_the_gate_keeps_working(self):
		self.set_state(st("hold"))
		for fn in self.GATE_METHODS:
			with self.subTest(fn=fn):
				self.request(f"/api/method/estate_ops.access.gate.{fn}")
				enforce.before_request()  # no exception: the guard's verification and logging go through
				self.assertTrue(frappe.flags.mute_emails)  # notices stay stopped

	def test_the_gate_keeps_working_for_the_guards_own_session_methods(self):
		self.set_state(st("hold"))
		for path in ("/gate", "/api/method/estate_ops.gate.redeem_key", "/api/method/estate_ops.gate.end_shift"):
			with self.subTest(path=path):
				self.request(path)
				enforce.before_request()

	def test_issuing_codes_and_staff_tools_stay_blocked(self):
		self.set_state(st("hold"))
		for path in ("/api/method/estate_ops.access.service.issue_code_as_staff", "/app/access-code", "/api/method/frappe.client.get_list"):
			with self.subTest(path=path):
				self.refused(path, "Administrator")

	def test_no_new_code_can_be_created_on_a_hold(self):
		for status in ("active", "warning", "cutoff", "grace"):
			with self.subTest(status=status):
				self.set_state(st(status))
				enforce.refuse_new_codes_on_hold()  # no exception
		self.set_state(st("hold"))
		with self.assertRaises(frappe.ValidationError):
			enforce.refuse_new_codes_on_hold()
		from estate_ops.access import service

		with self.assertRaises(frappe.ValidationError):
			service.create_code("any-unit", "A visitor")  # refused before anything else is looked at

	def test_the_manual_mode_is_gone(self):
		import importlib

		with self.assertRaises(ImportError):
			importlib.import_module("estate_ops.licensing.gate")
		self.assertFalse(hasattr(enforce, "gate_manual"))
		self.assertFalse(hasattr(core, "MANUAL_GATE_TEXT"))
