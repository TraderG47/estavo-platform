"""NETAVO release 1 (holds and status, mode none), built and tested against the mock generated from the frozen v1.0.1 contract (tools/netavo_mock.py). No real NETAVO is ever contacted."""
import sys
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, now_datetime

from estate_ops.netavo import api, service
from estate_ops.utils.estate_test_fixtures import make_company, make_unit
from estate_ops.utils.role_users import make_user

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from netavo_mock import MockNetavo  # noqa: E402

SECRET = "mock-secret-0123456789"


class Flaky:
	"""A transport that cannot reach NETAVO for the first `down` calls, then passes everything on to the mock."""

	def __init__(self, mock, down=0):
		self.mock, self.down = mock, down

	def request(self, *a, **kw):
		if self.down > 0 and "/oauth/token" not in a[1]:
			self.down -= 1

			class R:
				status, body = 0, {"code": "network"}

			return R()
		return self.mock.request(*a, **kw)


class Base(IntegrationTestCase):
	def setUp(self):
		self.company = make_company("Netavo Test Estate")
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(frappe.set_user, "Administrator")
		self.mock = MockNetavo()
		self.mock.add_client("estavo-test", SECRET, ["services:read", "services:control"])
		self.mock.add_service("svc-1", pppoe_username="resident-one", customer_name="Resident One", plan="home-20")
		self.mock.add_service("svc-2", pppoe_username="resident-two", customer_name="Resident Two")
		self.transport = Flaky(self.mock)
		for target in (patch("estate_ops.services.service_enabled", return_value=True), patch.object(api, "client_for", side_effect=lambda company=None: api.Client(self.transport, "estavo-test", SECRET, company=company, scopes="services:read services:control", cache_key="netavo_token:test"))):
			target.start()
			self.addCleanup(target.stop)
		frappe.cache.delete_value("netavo_token:test")
		self.unit = make_unit(self.company)
		self.other = make_unit(self.company)
		frappe.set_user(make_user("Estate Administrator"))

	def link(self, unit=None, service_id="svc-1"):
		return service.link_unit((unit or self.unit).name, service_id)

	def hold(self, **kw):
		args = dict(unit=self.unit.name, hold_type="pause", mode="walled_garden", reason_code="estate_dues_unpaid", reason="Dues unpaid for two months", dry_run=0)
		args.update(kw)
		return service.place_hold(**args)


class TestLinks(Base):
	def test_a_lookup_previews_and_a_link_confirms_with_netavo_and_reads_the_status(self):
		found = service.lookup(self.unit.name, username="resident-one")
		self.assertIn("service_id", found)
		name = self.link()
		row = frappe.get_doc("ISP Service Link", name)
		self.assertEqual((row.service_id, row.active, row.username, row.customer_name), ("svc-1", 1, "resident-one", "Resident One"))
		self.assertTrue(row.effective_status)

	def test_one_link_per_unit_and_per_service_and_only_a_real_service(self):
		self.link()
		with self.assertRaisesRegex(frappe.ValidationError, "already linked"):
			self.link(service_id="svc-2")
		with self.assertRaisesRegex(frappe.ValidationError, "already linked"):
			self.link(unit=self.other)
		with self.assertRaisesRegex(frappe.ValidationError, "does not know"):
			self.link(unit=self.other, service_id="nope")

	def test_unlinking_needs_a_reason_and_no_hold(self):
		name = self.link()
		self.hold()
		with self.assertRaisesRegex(frappe.ValidationError, "Release"):
			service.unlink(name, "moved")
		hold = frappe.db.get_value("ISP Hold", {"link": name}, "name")
		service.release_hold(hold, "paid")
		with self.assertRaises(frappe.ValidationError):
			service.unlink(name, "")
		service.unlink(name, "service ended")
		self.assertEqual(frappe.db.get_value("ISP Service Link", name, "active"), 0)

	def test_nothing_works_while_the_service_is_off_for_the_estate(self):
		with patch("estate_ops.services.service_enabled", return_value=False):
			with self.assertRaisesRegex(frappe.ValidationError, "not switched on"):
				service.lookup(self.unit.name, username="x")
			with self.assertRaisesRegex(frappe.ValidationError, "not switched on"):
				self.link()


class TestHolds(Base):
	def setUp(self):
		super().setUp()
		self.link_name = self.link()

	def test_a_dry_run_shows_what_would_happen_and_creates_nothing(self):
		out = self.hold(dry_run=1)
		self.assertTrue(out["dry_run"])
		self.assertFalse(frappe.db.exists("ISP Hold", {"link": self.link_name}))
		self.assertEqual(self.mock.services["svc-1"]["effective_status"], "active")

	def test_a_hold_is_placed_recorded_and_visible_in_the_status(self):
		out = self.hold()
		hold = frappe.get_doc("ISP Hold", out["hold"])
		self.assertEqual((hold.state, bool(hold.hold_id), hold.requested_by), ("Active", True, frappe.session.user))
		self.assertEqual(self.mock.services["svc-1"]["effective_status"], "suspended")
		self.assertIn("external_hold", frappe.db.get_value("ISP Service Link", self.link_name, "suspension_reasons"))
		self.assertEqual(self.mock.holds[hold.hold_id]["client_reference"], hold.name)  # NETAVO holds OUR reference

	def test_the_rules_of_a_manual_hold(self):
		with self.assertRaisesRegex(frappe.ValidationError, "10 characters"):
			self.hold(reason="too short")
		with self.assertRaisesRegex(frappe.ValidationError, "attachment"):
			self.hold(reason_code="legal")
		with self.assertRaises(frappe.ValidationError):
			self.hold(hold_type="shred")
		with self.assertRaisesRegex(frappe.PermissionError, "President"):
			self.hold(hold_type="terminate", reason_code="legal", attachment="/private/files/decision.pdf")
		self.hold()
		with self.assertRaisesRegex(frappe.ValidationError, "already holds"):
			self.hold()

	def test_only_the_president_terminates_and_needs_an_attachment(self):
		frappe.set_user(make_user("Estate President"))
		with self.assertRaisesRegex(frappe.ValidationError, "attachment"):
			self.hold(hold_type="terminate")
		out = self.hold(hold_type="terminate", attachment="/private/files/decision.pdf")  # release 1b: it waits for approval (test_netavo_1b)
		self.assertEqual((frappe.db.get_value("ISP Hold", out["hold"], "hold_type"), out["state"]), ("terminate", "Awaiting Approval"))

	def test_a_resident_or_an_estate_office_user_cannot_place_or_link(self):
		frappe.set_user(make_user("Resident"))
		with self.assertRaises(frappe.PermissionError):
			self.hold()
		frappe.set_user(make_user("Estate Office"))
		with self.assertRaises(frappe.PermissionError):
			self.hold()

	def test_release_frees_the_service_and_needs_a_reason(self):
		name = self.hold()["hold"]
		with self.assertRaises(frappe.ValidationError):
			service.release_hold(name, "")
		self.assertEqual(service.release_hold(name, "The resident paid"), "released")
		self.assertEqual(frappe.db.get_value("ISP Hold", name, "state"), "Released")
		self.assertEqual(self.mock.services["svc-1"]["suspension_reasons"], [])  # the reason is gone; the network step finishes on NETAVO's side (hold.applied)
		with self.assertRaisesRegex(frappe.ValidationError, "not active"):
			service.release_hold(name, "again")


class TestPause(Base):
	def setUp(self):
		super().setUp()
		self.link()

	def test_the_kill_switch_stops_new_holds_but_releases_still_go_through(self):
		name = self.hold()["hold"]
		with patch.dict(frappe.local.conf, {"netavo_paused": 1}):
			with self.assertRaisesRegex(frappe.ValidationError, "paused"):
				self.hold(unit=self.unit.name)
			self.assertEqual(service.release_hold(name, "paid while paused"), "released")

	def test_a_lapsed_licence_or_an_empty_credit_is_the_same_pause(self):
		class State:
			on_hold, credit = True, None

		with patch("estate_ops.licensing.api.state", return_value=State()):
			with self.assertRaisesRegex(frappe.ValidationError, "paused"):
				self.hold()
			self.assertIn("paused", service.paused_reason())
		State.on_hold, State.credit = False, "hold"
		with patch("estate_ops.licensing.api.state", return_value=State()):
			self.assertTrue(service.paused_reason())


class TestFailures(Base):
	def setUp(self):
		super().setUp()
		self.link_name = self.link()

	def test_netavo_refusing_leaves_nothing_active_and_says_why(self):
		self.mock.clients["estavo-test"]["allowed_reason_codes"] = ["owner_request"]
		with self.assertRaisesRegex(frappe.ValidationError, "refused"):
			self.hold()
		hold = frappe.get_all("ISP Hold", filters={"link": self.link_name}, fields=["state", "problem"])[0]
		self.assertEqual(hold.state, "Refused")
		self.assertIn("reason_code_not_allowed", hold.problem)

	def test_an_unreachable_netavo_queues_the_hold_and_the_daily_job_places_it_once(self):
		self.transport.down = 1
		out = self.hold()
		self.assertEqual(frappe.db.get_value("ISP Hold", out["hold"], "state"), "Pending")
		self.assertEqual(frappe.db.count("ISP Outbox", {"hold": out["hold"], "state": "Pending"}), 1)
		self.assertEqual(self.mock.services["svc-1"]["effective_status"], "active")
		frappe.db.set_value("ISP Outbox", {"hold": out["hold"]}, "next_try", add_days(now_datetime(), -1))
		self.assertEqual(service.daily(self.company)["retried"], 1)
		self.assertEqual(frappe.db.get_value("ISP Hold", out["hold"], "state"), "Active")
		service.daily(self.company)
		self.assertEqual(len([h for h in self.mock.holds.values() if h["service_id"] == "svc-1"]), 1)  # one hold on their side, whatever the retries

	def test_it_gives_up_after_the_limit_and_says_so(self):
		self.transport.down = 100
		out = self.hold()
		for _ in range(service.MAX_TRIES):
			frappe.db.set_value("ISP Outbox", {"hold": out["hold"]}, "next_try", add_days(now_datetime(), -1))
			service.daily(self.company)
		self.assertEqual((frappe.db.get_value("ISP Outbox", {"hold": out["hold"]}, "state"), frappe.db.get_value("ISP Hold", out["hold"], "state")), ("Gave up", "Failed"))

	def test_a_release_while_unreachable_is_queued_and_goes_later(self):
		name = self.hold()["hold"]
		self.transport.down = 1
		self.assertEqual(service.release_hold(name, "paid"), "queued")
		self.assertEqual(frappe.db.get_value("ISP Hold", name, "state"), "Active")
		frappe.db.set_value("ISP Outbox", {"hold": name}, "next_try", add_days(now_datetime(), -1))
		service.daily(self.company)
		self.assertEqual(frappe.db.get_value("ISP Hold", name, "state"), "Released")
		self.assertEqual(self.mock.services["svc-1"]["suspension_reasons"], [])

	def test_an_expired_token_is_renewed_once_and_the_call_succeeds(self):
		self.link(unit=self.other, service_id="svc-2")
		token = frappe.cache.get_value("netavo_token:test")
		self.mock.expire(token)
		self.assertTrue(service.lookup(self.unit.name, username="resident-one"))
		self.assertNotEqual(frappe.cache.get_value("netavo_token:test"), token)

	def test_not_connected_is_said_plainly(self):
		with patch.object(api, "client_for", side_effect=api.NetavoError(0, "not_connected", "x")):
			with self.assertRaisesRegex(frappe.ValidationError, "could not find"):
				service.lookup(self.unit.name, username="resident-one")


class TestTheDailyJobAndTheLog(Base):
	def setUp(self):
		super().setUp()
		self.link_name = self.link()

	def test_a_hold_released_on_the_netavo_side_is_reconciled(self):
		name = self.hold()["hold"]
		hold_id = frappe.db.get_value("ISP Hold", name, "hold_id")
		gone = {"hold_id": hold_id, "state": "released", "release_trigger": "isp", "network_state": "applied"}
		with patch.object(api.Client, "holds_of", return_value={"data": [gone]}):  # the mock answers a hold list from the schema alone, so this is the answer NETAVO would give
			self.assertEqual(service.daily(self.company)["reconciled"], 1)
		self.assertEqual(frappe.db.get_value("ISP Hold", name, "state"), "Released")

	def test_switching_the_service_off_winds_down_every_hold(self):
		name = self.hold()["hold"]
		with patch("estate_ops.services.service_enabled", return_value=False):
			self.assertEqual(service.daily(self.company)["wound_down"], 1)
		self.assertEqual((frappe.db.get_value("ISP Hold", name, "state"), self.mock.services["svc-1"]["suspension_reasons"]), ("Released", []))

	def test_every_call_is_logged_with_who_and_why_and_never_a_secret(self):
		self.hold()
		rows = frappe.get_all("ISP Call Log", fields=["method", "endpoint", "status", "requested_by", "client_reference", "idempotency_key", "request", "response"])
		holds = [r for r in rows if r.endpoint.endswith("/holds") and r.method == "POST"]
		self.assertTrue(holds)
		self.assertEqual((holds[0].requested_by, holds[0].status), (frappe.session.user, 201))
		self.assertTrue(holds[0].client_reference and holds[0].idempotency_key)
		dump = " ".join(f"{r.request} {r.response}" for r in rows)
		self.assertNotIn(SECRET, dump)
		self.assertNotIn(frappe.cache.get_value("netavo_token:test") or "no-token", dump)

	def test_the_call_log_and_holds_are_records_that_cannot_be_deleted(self):
		self.hold()
		for dt in ("ISP Call Log", "ISP Hold", "ISP Service Link"):
			name = frappe.get_all(dt, pluck="name")[0]
			with self.assertRaises(frappe.ValidationError):
				frappe.delete_doc(dt, name, ignore_permissions=True, force=True)

	def test_the_panel_is_for_staff_and_empty_when_off(self):
		self.assertTrue(service.unit_panel(self.unit.name)["enabled"])
		frappe.set_user(make_user("Resident"))
		self.assertEqual(service.unit_panel(self.unit.name), {"enabled": False})
		frappe.set_user("Administrator")
		with patch("estate_ops.services.service_enabled", return_value=False):
			self.assertEqual(service.unit_panel(self.unit.name), {"enabled": False})
