"""Payments through Paystack via estavo-hooks (spec 6). Mock mode only: no test calls estavo-hooks or Paystack; events arrive
through hooks_client.handle_event, signed with a test credential exactly as estavo-hooks signs them."""

import json
import pathlib
import threading
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_to_date, add_months, flt, get_datetime, get_first_day, now_datetime, today

from estate_ops.estate_ops.doctype.gateway_event.gateway_event import GatewayEvent
from estate_ops.billing import credit as credit_mod
from estate_ops.billing import suspension
from estate_ops.billing.setup import setup_billing
from estate_ops.utils.role_users import as_user
from estate_ops.payments import accounting, fees, gateway, jobs, processing, sessions
from estate_ops.payments import portal as pay_portal
from estate_ops.payments import hooks_client, paystack, service_user
from estate_ops.payments.providers import GatewayError
from estate_ops.utils import account_status as status_mod
from estate_ops.utils.estate_test_fixtures import add_occupant, make_company, make_contact, make_customer, make_invoice, make_unit, unique_phone

COMMIT = patch.object(frappe.db, "commit")
TOKEN = "test-hooks-credential-0123456789abcdefghij"


def verified(txn, amount=None, status="success", ref="PSKVERIFY1") -> dict:
	"""Paystack's verify answer for a session (amount in kobo)."""
	amount = txn.gross_amount if amount is None else amount
	return {"id": ref, "reference": txn.our_ref, "amount": int(round(float(amount) * 100)), "currency": "NGN", "status": status,
		"paid_at": "2026-11-12T10:00:00.000Z", "authorization": {"sender_name": "LATE PAYER"}}


def forward(payload: dict, token: str = TOKEN, ts: int | None = None, env: str = "test", signed_env: str | None = None) -> tuple:
	"""An event as estavo-hooks forwards it: (status, detail) from the site's handler. signed_env lets a test sign one
	environment and claim another."""
	import hashlib
	import hmac
	import time

	raw = json.dumps(payload).encode()
	ts = str(int(time.time()) if ts is None else ts)
	sig = hmac.new(token.encode(), f"{ts}.{signed_env or env}.".encode() + raw, hashlib.sha256).hexdigest()
	return hooks_client.handle_event(raw, ts, sig, env=env)
COMPANY = "Phase5 Payments Test Co"
NOTHING_SENT = patch("estate_ops.whatsapp.notify._enqueue")


def first_of(ago):
	return get_first_day(add_months(today(), -ago))


def naira(kobo):
	return fees.to_naira(kobo)


_SERVICE_USER_READY = False


def ensure_service_user_once():
	"""service_user.ensure() saves about 40 permission records (about 25 seconds) and gives the same result every time, so it
	runs once per test process, not before every test. The tests that check the service user itself still call ensure()."""
	global _SERVICE_USER_READY
	if not _SERVICE_USER_READY:
		service_user.ensure()  # the "Payment Gateway" user (and its Company permission for the test companies)
		frappe.db.commit()
		_SERVICE_USER_READY = True


class Base(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_company(COMPANY)
		frappe.db.commit()
		ensure_service_user_once()

	def setUp(self):
		COMMIT.start()
		self.addCleanup(COMMIT.stop)
		NOTHING_SENT.start()
		self.addCleanup(NOTHING_SENT.stop)
		self.company = COMPANY
		setup_billing(self.company)
		self.customer = make_customer(f"Pay {frappe.generate_hash(length=6)}")
		self.contact = make_contact("Payer", unique_phone())
		self.unit = make_unit(self.company, unit_type="Standalone", building_type="Standalone")
		add_occupant(self.unit, self.contact, self.customer, role="Primary Resident", is_primary=1)
		frappe.local.conf["estavo_hooks_token"] = TOKEN
		self.addCleanup(frappe.local.conf.pop, "estavo_hooks_token", None)
		self.addCleanup(paystack.MOCK_VERIFY.clear)
		self.account = self.make_account()
		self.settings(active_gateway_account=self.account.name, payments_fallback_email="payments@kingsbayestate.example", notifications_enabled=0, billing_enabled=1)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	# -- builders -------------------------------------------------------------------
	def make_account(self, environment="sandbox", mock=1):
		return frappe.get_doc(
			{
				"doctype": "Estate Payment Gateway", "account_name": f"Test Paystack {(tag := frappe.generate_hash(length=6))}", "gateway_id": f"test-paystack-{tag}", "provider": "Paystack",
				"environment": environment, "mock_mode": mock, "enabled": 1, "companies": [{"company": self.company}],
				# the schedule these tests' amounts were worked out with: 1 % + 7.5 % VAT on the fee, capped at 1,000, no flat fee;
				# Paystack's model rounds the total up to the naira: 10,000 net is 10,109 (fee 101.40 + VAT 7.60)
				"fee_percent": 1, "fee_flat": 0, "fee_flat_waived_below": 0, "fee_cap": 1000, "fee_vat_enabled": 1, "fee_vat_percent": 7.5,
			}
		).insert(ignore_permissions=True)

	def settings(self, **values):
		doc = frappe.get_doc("Estate Settings", self.company)
		for k, v in values.items():
			doc.set(k, v)
		doc.save(ignore_permissions=True)
		return doc

	def mode(self, mode="Demo", testers=None):
		doc = frappe.get_doc("Estate Settings", self.company)
		doc.payment_mode = mode
		doc.set("demo_testers", [{"user": u} for u in (testers or [])])
		doc.save(ignore_permissions=True)

	def bill(self, ago, kind="Estate", amount=1000):
		return make_invoice(self.company, self.customer.name, self.unit.name, first_of(ago), amount, kind)

	def add_credit(self, amount):
		from erpnext.accounts.party import get_party_account

		cash = frappe.db.get_value("Account", {"company": self.company, "account_type": ["in", ["Cash", "Bank"]], "is_group": 0}, "name")
		entry = frappe.get_doc(
			{
				"doctype": "Payment Entry", "payment_type": "Receive", "company": self.company, "posting_date": today(), "party_type": "Customer",
				"party": self.customer.name, "paid_from": get_party_account("Customer", self.customer.name, self.company), "paid_to": cash,
				"paid_amount": amount, "received_amount": amount, "reference_no": "T", "reference_date": today(),
			}
		)
		entry.insert(ignore_permissions=True)
		entry.submit()
		return entry

	def user(self, role="Customer"):
		return frappe.get_doc({"doctype": "User", "email": f"p.{frappe.generate_hash(length=6)}@example.com", "first_name": "P", "send_welcome_email": 0, "roles": [{"role": role}]}).insert(ignore_permissions=True).name

	def session(self, purpose="everything", amount=None, mode="Demo", user=None, method="transfer"):
		user = user or self.user("Estate Administrator")
		self.last_user = user
		self.mode(mode, [user] if mode == "Demo" else [])
		frappe.set_user("Administrator")
		return sessions.start_session(self.customer.name, self.unit.name, purpose, amount, user=user, method=method)

	def pay(self, txn, amount=None, status="SUCCESS", ref=None, token=TOKEN, share=None, env=None):
		"""A Paystack event for a session, forwarded by estavo-hooks (signed with the site's credential), with Paystack's verify
		answer set to match: charge.success with the amount paid, or charge.failed. Runs as Guest, like a real forwarded event.
		The site answers "queued" and works on the stored event afterwards (at once under tests): the (status, detail) returned
		here is that processing's outcome when there was one, else the site's answer."""
		amount = txn.gross_amount if amount is None else amount
		data = {"id": ref or f"PSK{frappe.generate_hash(length=10)}", "reference": txn.our_ref, "amount": int(round(float(amount) * 100)), "currency": "NGN",
			"status": "success" if status == "SUCCESS" else "failed", "gateway_response": "Approved" if status == "SUCCESS" else "Declined",
			"paid_at": "2026-11-12T10:00:00.000Z", "authorization": {"sender_name": "A PAYER", "sender_bank": "Test Bank"}}
		paystack.MOCK_VERIFY[txn.our_ref] = dict(data)
		payload = {"event": "charge.success" if status == "SUCCESS" else "charge.failed", "data": data}
		outcome = []

		def run_now(_account, _reference, _event_type, event):
			outcome.append(paystack.process_stored_event(event))

		frappe.set_user("Guest")  # a forwarded event has no user: the processing chain must work as Guest
		try:
			with patch.object(paystack, "_enqueue", run_now):
				# estavo-hooks forwards on the path of the issuing account's environment (sandbox = test)
				answer = forward(payload, token, env=env or ("live" if txn.environment == "live" else "test"))
		finally:
			frappe.set_user("Administrator")
		return (tuple(outcome[0]) if answer == (200, "queued") and outcome and outcome[0] else answer), payload


# --- configurable missed-payment checks (Estate Settings) and the sandbox outage switch --------------------------------

class TestReconcileSettings(Base):
	def setUp(self):
		super().setUp()
		patcher = patch.object(jobs, "estates", return_value=[self.company])  # the test site has other estates' settings rows too
		patcher.start()
		self.addCleanup(patcher.stop)

	def set_last(self, minutes_ago):
		frappe.db.set_value("Estate Settings", self.company, "last_reconcile_run", None if minutes_ago is None else add_to_date(now_datetime(), minutes=-minutes_ago), update_modified=False)

	def test_defaults_are_on_every_ten_minutes_with_both_extra_runs_on(self):
		doc = frappe.get_doc("Estate Settings", self.company)
		self.assertEqual([int(doc.get(f)) for f in ("reconcile_enabled", "reconcile_interval_minutes", "reconcile_on_startup_and_deploy", "reconcile_before_suspension_run")], [1, 10, 1, 1])

	def test_the_interval_is_respected_and_a_change_applies_at_once(self):
		self.settings(reconcile_interval_minutes=300)
		self.set_last(60)  # an hour ago, interval 5 hours: not due
		with patch.object(jobs, "reconcile") as run:
			jobs.scheduled_reconcile()
			self.assertEqual(run.call_count, 0)
			self.set_last(301)  # due
			jobs.scheduled_reconcile()
			self.assertEqual(run.call_count, 1)
		self.set_last(60)
		with patch.object(jobs, "reconcile") as run:
			self.settings(reconcile_interval_minutes=30)  # shortened: due on the very next tick, no restart
			jobs.scheduled_reconcile()
			self.assertEqual(run.call_count, 1)
		self.set_last(0)
		with patch.object(jobs, "reconcile") as run:  # a 5-minute interval is not skipped by a few seconds of drift
			self.settings(reconcile_interval_minutes=5)
			frappe.db.set_value("Estate Settings", self.company, "last_reconcile_run", add_to_date(now_datetime(), minutes=-4, seconds=-30), update_modified=False)
			jobs.scheduled_reconcile()
			self.assertEqual(run.call_count, 1)

	def test_a_run_records_when_and_what(self):
		self.set_last(None)
		jobs.scheduled_reconcile()
		row = frappe.db.get_value("Estate Settings", self.company, ["last_reconcile_run", "last_reconcile_result"], as_dict=True)
		self.assertTrue(row.last_reconcile_run)
		self.assertIn("posted", row.last_reconcile_result)

	def test_switched_off_means_no_run_of_any_kind(self):
		self.settings(reconcile_enabled=0)
		self.set_last(None)
		txn_inv = self.bill(0, amount=10000)
		txn = self.session("everything")
		paystack.MOCK_VERIFY[txn.our_ref] = verified(txn)  # Paystack has the payment; our webhook never came
		with patch.object(jobs, "reconcile") as run:
			jobs.scheduled_reconcile()
			jobs.expire_and_query()
			jobs.reconcile_after_deploy()
			jobs.reconcile_before_suspension()
			self.assertEqual(run.call_count, 0)
		jobs.scheduled_reconcile()
		jobs.reconcile_after_deploy()
		jobs.reconcile_before_suspension()
		self.assertIsNone(frappe.db.get_value("Gateway Transaction", txn.name, "payment_entry"))  # the missed payment was NOT recorded
		self.assertEqual(frappe.db.get_value("Sales Invoice", txn_inv.name, "outstanding_amount"), 10000)
		self.settings(reconcile_enabled=1)  # and when it is switched back on it is picked up
		jobs.scheduled_reconcile()
		self.assertTrue(frappe.db.get_value("Gateway Transaction", txn.name, "payment_entry"))

	def test_the_pre_suspension_run_follows_its_own_switch(self):
		with patch.object(jobs, "reconcile") as run:
			jobs.reconcile_before_suspension()
			self.assertEqual((run.call_count, run.call_args.kwargs.get("everything")), (1, True))
		self.settings(reconcile_before_suspension_run=0)
		with patch.object(jobs, "reconcile") as run:
			jobs.reconcile_before_suspension()
			self.assertEqual(run.call_count, 0)
			self.set_last(None)
			jobs.scheduled_reconcile()  # the other runs are not affected by this switch
			self.assertEqual(run.call_count, 1)

	def test_the_monthly_suspension_job_runs_the_check_first(self):
		with patch.object(jobs, "reconcile_before_suspension") as pre, patch.object(suspension, "check_company"):
			suspension.run_monthly_check()
			self.assertEqual(pre.call_count, 1)

	def test_the_startup_and_deploy_switch(self):
		with patch.object(jobs, "reconcile") as run:
			jobs.reconcile_after_deploy()
			self.assertEqual(run.call_count, 1)
			self.settings(reconcile_on_startup_and_deploy=0)
			jobs.reconcile_after_deploy()
			self.assertEqual(run.call_count, 1)  # off: no deploy run
			self.set_last(600)  # a long silence: the scheduled run does not widen to every session either
			jobs.scheduled_reconcile()
			self.assertEqual((run.call_count, run.call_args.kwargs.get("everything")), (2, False))

	def test_the_interval_must_be_from_5_to_1440(self):
		for bad in (4, 1441, 0):
			with self.assertRaises(frappe.ValidationError):
				self.settings(reconcile_interval_minutes=bad)
		for good in (5, 300, 1440):
			self.settings(reconcile_interval_minutes=good)

	def test_every_change_records_who_and_when(self):
		before = frappe.db.count("Gateway Change Log")
		self.settings(reconcile_interval_minutes=45)
		self.settings(reconcile_enabled=0)
		rows = frappe.get_all("Gateway Change Log", fields=["what", "old_value", "new_value", "changed_by", "creation"], order_by="creation desc", limit=2)
		self.assertEqual(frappe.db.count("Gateway Change Log"), before + 2)
		self.assertTrue(all(r.changed_by and r.creation for r in rows))
		self.assertEqual(sorted((r.what, r.old_value, r.new_value) for r in rows),
			[("Missed-payment check interval (minutes) changed", "10", "45"), ("Missed-payment checks on changed", "1", "0")])

	def test_a_system_manager_can_change_the_switches_and_an_estate_manager_or_ordinary_user_cannot(self):
		admin_user = self.user("System Manager")
		frappe.set_user(admin_user)
		self.addCleanup(frappe.set_user, "Administrator")
		out = jobs.update_reconcile_settings(self.company, 1, 120, 0, 1)
		self.assertEqual(out["interval"], 120)
		self.assertEqual(frappe.db.get_value("Estate Settings", self.company, "reconcile_on_startup_and_deploy"), 0)
		self.assertEqual(frappe.db.get_value("Gateway Change Log", {"what": "Missed-payment check interval (minutes) changed"}, "changed_by"), admin_user)
		with self.assertRaises(frappe.ValidationError):
			jobs.update_reconcile_settings(self.company, 1, 3, 1, 1)  # out of range, even for a System Manager
		frappe.set_user(self.user("Estate Administrator"))  # can read the checks, cannot change them
		with self.assertRaises(frappe.PermissionError):
			jobs.update_reconcile_settings(self.company, 0, 10, 1, 1)
		frappe.set_user(self.user("Customer"))
		with self.assertRaises(frappe.PermissionError):
			jobs.update_reconcile_settings(self.company, 0, 10, 1, 1)

	def test_the_accountant_workspace_card_counts_estates_with_checks_off(self):
		self.settings(reconcile_enabled=0)
		card = frappe.get_doc("Number Card", "Missed-payment checks switched off")
		self.assertEqual(json.loads(card.filters_json), [["Estate Settings", "reconcile_enabled", "=", 0, False]])
		self.assertEqual(frappe.db.count("Estate Settings", {"reconcile_enabled": 0, "name": self.company}), 1)


class TestFees(IntegrationTestCase):
	def test_uncapped_fee_is_grossed_up_so_the_estate_receives_exactly_the_net(self):
		for net in (1_000_00, 10_000_00, 20_500_00, 50_000_00):
			out = fees.compute(net)
			base_on_gross = out["gross"] * 0.01
			gateways_take = base_on_gross * 1.075
			self.assertAlmostEqual(out["gross"] - gateways_take, net, delta=1.5)  # received == net, to the kobo
			self.assertEqual(out["gross"], net + out["fee"])
			self.assertEqual(out["fee"], out["base_fee"] + out["vat"])

	def test_exact_cases(self):
		out = fees.compute(10_000_00)
		self.assertEqual((out["gross"], out["fee"]), (10_108_67, 108_67))
		self.assertEqual((out["base_fee"], out["vat"]), (101_09, 7_58))

	def test_cap_threshold_is_98925_naira_like_v1(self):
		at = fees.compute(98_925_00)  # gross exactly 100,000: base fee exactly the cap
		self.assertEqual((at["gross"], at["base_fee"], at["vat"], at["fee"]), (100_000_00, 1_000_00, 75_00, 1_075_00))

	def test_capped_fee_is_flat(self):
		for net in (99_000_00, 500_000_00):
			out = fees.compute(net)
			self.assertEqual((out["base_fee"], out["vat"], out["fee"], out["gross"]), (1_000_00, 75_00, 1_075_00, net + 1_075_00))

	def test_vat_off(self):
		out = fees.compute(10_000_00, vat_enabled=False)
		self.assertEqual(out["vat"], 0)
		self.assertEqual(out["gross"], 10_101_01)  # 10000 / 0.99
		capped = fees.compute(500_000_00, vat_enabled=False)
		self.assertEqual((capped["fee"], capped["vat"]), (1_000_00, 0))

	def test_zero_percent_means_no_surcharge(self):
		self.assertEqual(fees.compute(10_000_00, percent=0), {"net": 10_000_00, "base_fee": 0, "vat": 0, "fee": 0, "gross": 10_000_00})

	def test_absurd_settings_fall_back_to_an_additive_fee(self):
		out = fees.compute(10_000_00, percent=99, cap_kobo=500_00)
		self.assertEqual(out["fee"], 537_50)  # capped base 500 + 7.5% VAT
		self.assertEqual(out["gross"], out["net"] + out["fee"])


# --- the gateway account, its key and the payment mode ---------------------------------------------
class TestGatewayAccount(Base):
	def test_blank_fees_take_paystacks_schedule_and_a_zero_is_kept(self):
		tag = frappe.generate_hash(length=6)
		blank = frappe.get_doc({"doctype": "Estate Payment Gateway", "account_name": f"Blank {tag}", "gateway_id": f"blank-{tag}",
		                        "environment": "sandbox", "mock_mode": 1, "companies": [{"company": self.company}]}).insert(ignore_permissions=True)
		self.assertEqual((blank.fee_percent, blank.fee_flat, blank.fee_flat_waived_below, blank.fee_cap), (1.5, 100, 2500, 2000))
		zero = self.make_account()  # fee_flat, its waiver threshold set to 0 on purpose
		self.assertEqual((zero.fee_percent, zero.fee_flat, zero.fee_flat_waived_below, zero.fee_cap), (1, 0, 0, 1000))

	def test_the_id_is_a_slug_set_once_and_the_label_is_separate(self):
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc({"doctype": "Estate Payment Gateway", "gateway_id": "Bad Id!", "account_name": "Whatever", "environment": "sandbox", "mock_mode": 1}).insert(ignore_permissions=True)
		self.assertEqual(self.account.name, self.account.gateway_id)
		self.assertTrue(self.account.account_name.startswith("Test Paystack"))
		meta = frappe.get_meta("Estate Payment Gateway")
		self.assertEqual(meta.get_field("gateway_id").set_only_once, 1)
		clearing = frappe.db.get_value("Estate Payment Gateway Company", {"parent": self.account.name, "company": self.company}, "clearing_account")
		self.assertTrue(clearing.startswith("Paystack Clearing (Test)"))  # named for the environment, not the merchant or the label
		self.assertNotIn("Flexsource", clearing)

	def test_our_doctype_no_longer_clashes_with_erpnexts_payment_gateway_account(self):
		self.assertEqual(frappe.db.get_value("DocType", "Estate Payment Gateway", "module"), "Estate Ops")
		self.assertEqual(frappe.db.get_value("DocType", "Payment Gateway Account", "module"), "Accounts")  # ERPNext's own, restored
		self.assertTrue(frappe.get_meta("Payment Gateway Account").has_field("payment_gateway"))
		self.assertFalse(frappe.get_meta("Payment Gateway Account").has_field("mock_mode"))
		self.assertFalse(frappe.db.exists("DocType", "Payment Gateway Account Company"))

	def test_merchant_note_and_bank_account_fields(self):
		meta = frappe.get_meta("Estate Payment Gateway")
		self.assertEqual(meta.get_field("merchant_note").fieldtype, "Small Text")
		self.assertFalse(meta.has_field("merchant_owner"))
		bank = meta.get_field("settlement_account")
		self.assertIn("Paystack settles", bank.description)
		self.assertFalse(bank.reqd)
		self.assertFalse(self.account.settlement_account)  # blank on a new gateway

	def test_the_site_never_holds_a_paystack_key(self):
		"""Spec 9.4: the key lives in estavo-hooks only. No Password field on the gateway account, none in the site config."""
		meta = frappe.get_meta("Estate Payment Gateway")
		self.assertFalse([f.fieldname for f in meta.fields if f.fieldtype == "Password"])
		for field in ("secret_key", "webhook_signing_secret", "enforce_source_ip", "target_pool_size", "simulate_webhook_outage"):
			self.assertFalse(meta.has_field(field), field)
		self.assertEqual(meta.get_field("provider").options, "Paystack")
		self.assertFalse([k for k in frappe.get_site_config() if "paystack" in k.lower() and "key" in k.lower()])

	def test_clearing_ledger_names_by_environment_with_a_fallback_for_a_second_account(self):
		company = "Phase5 Naming Test Co"
		make_company(company)
		mk = lambda gid, label, env: frappe.get_doc({"doctype": "Estate Payment Gateway", "gateway_id": gid, "account_name": label, "environment": env, "mock_mode": 1,
			"companies": [{"company": company}]}).insert(ignore_permissions=True)
		sandbox, live = mk("paystack-test-x", "Paystack - Test", "sandbox"), mk("paystack-live-x", "Paystack - Live", "live")
		abbr = frappe.db.get_value("Company", company, "abbr")
		self.assertEqual([r.clearing_account for r in sandbox.companies], [f"Paystack Clearing (Test) - {abbr}"])
		self.assertEqual([r.clearing_account for r in live.companies], [f"Paystack Clearing - {abbr}"])
		second = mk("paystack-test-y", "Second test", "sandbox")
		self.assertEqual([r.clearing_account for r in second.companies], [f"Paystack Clearing (Test) (Second test) - {abbr}"])  # never shares a ledger
		self.assertEqual(sandbox.save(ignore_permissions=True).companies[0].clearing_account, f"Paystack Clearing (Test) - {abbr}")  # and a re-save keeps its own

	def test_live_mode_refused_on_a_sandbox_account_and_demo_on_a_live_one(self):
		with self.assertRaises(frappe.ValidationError):
			self.settings(payment_mode="Live")
		live = self.make_account(environment="live")
		with self.assertRaises(frappe.ValidationError):
			self.settings(active_gateway_account=live.name, payment_mode="Demo")
		self.settings(active_gateway_account=live.name, payment_mode="Live")  # the matching pair is fine
		self.settings(active_gateway_account=self.account.name, payment_mode="Off")

	def test_an_account_in_use_cannot_change_environment_under_a_running_mode(self):
		self.mode("Demo")
		self.account.reload()
		self.account.environment = "live"
		with self.assertRaises(frappe.ValidationError):
			self.account.save(ignore_permissions=True)

	def test_mode_and_account_changes_are_logged(self):
		self.mode("Demo")
		whats = [l.what for l in frappe.get_all("Gateway Change Log", filters={"company": self.company}, fields=["what"])]
		self.assertIn("Payment mode changed", whats)

	def test_settings_ranges(self):
		for bad in ({"advance_months_cap": 13}, {"advance_months_cap": 0}, {"transfer_session_minutes": 14}, {"transfer_session_minutes": 481}, {"gateway_surcharge_percent": 100}):
			with self.assertRaises(frappe.ValidationError):
				self.settings(**bad)

	def test_clearing_account_fee_accounts_and_modes_are_created(self):
		clearing = frappe.db.get_value("Estate Payment Gateway Company", {"parent": self.account.name, "company": self.company}, "clearing_account")
		self.assertEqual(frappe.db.get_value("Account", clearing, "account_type"), "Bank")
		for name in (accounting.CHARGES, accounting.RECOVERED, accounting.VAT):
			self.assertTrue(frappe.db.exists("Account", {"company": self.company, "account_name": name}))
		self.assertEqual(frappe.db.get_value("Account", {"company": self.company, "account_name": accounting.VAT}, "root_type"), "Liability")
		self.assertTrue(frappe.db.exists("Mode of Payment", "Paystack (Test)"))
		self.assertTrue(frappe.db.exists("Mode of Payment Account", {"parent": "Paystack (Test)", "company": self.company}))  # one default per Company; each payment names its own clearing account

class TestPaymentMode(Base):
	def test_off_offers_nobody(self):
		self.mode("Off")
		self.assertFalse(gateway.availability(self.company, self.user("Estate Administrator"))["available"])

	def test_demo_only_for_demo_testers_with_a_banner(self):
		self.bill(0)
		tester, other = self.user(), self.user()
		self.mode("Demo", [tester])
		self.assertEqual(gateway.availability(self.company, tester)["banner"], "DEMO - no real money")
		self.assertFalse(gateway.availability(self.company, other)["available"])
		self.assertFalse(gateway.availability(self.company, "Guest")["available"])

	def test_live_offers_every_user_on_a_live_account(self):
		live = self.make_account(environment="live")
		self.settings(active_gateway_account=live.name, payment_mode="Live")
		self.assertTrue(gateway.availability(self.company, self.user())["available"])
		self.assertIsNone(gateway.availability(self.company, self.user())["banner"])

	def test_a_session_cannot_be_started_when_off_or_for_a_non_tester(self):
		self.bill(0)
		self.mode("Off")
		with self.assertRaises(frappe.ValidationError):
			sessions.start_session(self.customer.name, self.unit.name, "everything", user=self.user())
		self.mode("Demo", [self.user()])
		with self.assertRaises(frappe.ValidationError):
			sessions.start_session(self.customer.name, self.unit.name, "everything", user=self.user())


# --- the options on the pay page and what a session records ---------------------------------------
class TestOptions(Base):
	def test_options_follow_what_is_owed(self):
		self.bill(2, amount=1000)
		self.bill(1, kind="LAWMA", amount=700)
		opts = {o["purpose"]: o for o in sessions.pay_options(self.customer.name, self.unit.name)["options"]}
		self.assertEqual(set(opts), {"everything", "lawma", "custom"})  # not suspended: no restore; owing: no pay ahead
		self.assertEqual((opts["everything"]["amount"], opts["lawma"]["amount"]), (1700, 700))
		self.assertEqual((opts["custom"]["min"], opts["custom"]["max"]), (1000, 1700))

	def test_nothing_owed_offers_only_pay_ahead(self):
		opts = sessions.pay_options(self.customer.name, self.unit.name)["options"]
		self.assertEqual([o["purpose"] for o in opts], ["ahead"])

	def test_pay_ahead_amounts_land_credit_on_whole_months(self):
		self.add_credit(5000)  # the unit costs 23,000 a month
		choices = sessions.pay_options(self.customer.name, self.unit.name)["options"][0]["choices"]
		self.assertEqual([c["amount"] for c in choices][:3], [18000, 41000, 64000])
		self.assertEqual(len(choices), 12)

	def test_pay_ahead_at_the_cap_offers_nothing_more(self):
		self.add_credit(12 * 23000)
		self.assertEqual(sessions.pay_options(self.customer.name, self.unit.name)["options"], [])
		self.settings(advance_months_cap=3)
		self.assertEqual(len(sessions.advance_choices(self.customer.name, self.unit.name, self.company)), 0)  # still at/over the lower cap

	def test_a_customer_billed_on_several_units_pays_ahead_in_months_of_the_total(self):
		second = make_unit(self.company, unit_type="Standalone", building_type="Standalone")
		add_occupant(second, make_contact("Second", unique_phone()), self.customer, role="Primary Resident", is_primary=1)
		self.assertEqual(sessions.monthly_basis(self.customer.name, self.unit.name), 46000)  # 2 x 23,000
		self.assertEqual(sessions.monthly_basis(self.customer.name, second.name), 46000)
		choices = sessions.pay_options(self.customer.name, self.unit.name)["options"][0]["choices"]
		self.assertEqual([c["amount"] for c in choices][:3], [46000, 92000, 138000])
		self.assertEqual(len(choices), 12)  # cap = 12 months of the TOTAL
		self.add_credit(5000)
		self.assertEqual([c["amount"] for c in sessions.advance_choices(self.customer.name, self.unit.name, self.company)][:2], [41000, 87000])
		self.settings(advance_months_cap=2)
		self.assertEqual([c["months"] for c in sessions.advance_choices(self.customer.name, second.name, self.company)], [1, 2])
		self.assertEqual(sessions.amount_for(self.customer.name, self.unit.name, "ahead", 41000), 41000)
		with self.assertRaises(frappe.ValidationError):
			sessions.amount_for(self.customer.name, self.unit.name, "ahead", 18000)  # a single-unit month is no longer an option

	def test_single_unit_customers_pay_ahead_exactly_as_before(self):
		self.assertEqual(sessions.monthly_basis(self.customer.name, self.unit.name), 23000)
		self.assertEqual([c["amount"] for c in sessions.advance_choices(self.customer.name, self.unit.name, self.company)][:2], [23000, 46000])

	def test_a_unit_billed_to_someone_else_does_not_count_towards_the_total(self):
		other = make_customer(f"Tenant {frappe.generate_hash(length=5)}")
		second = make_unit(self.company, unit_type="Standalone", building_type="Standalone")
		add_occupant(second, make_contact("Tenant", unique_phone()), other, role="Primary Resident", is_primary=1)
		frappe.db.set_value("Unit", second.name, "owner_customer", self.customer.name)  # we own it, the tenant pays the occupant charges
		self.assertEqual(sessions.monthly_basis(self.customer.name, self.unit.name), 23000)

	def test_pay_ahead_cap_is_configurable(self):
		self.settings(advance_months_cap=2)
		self.assertEqual([c["months"] for c in sessions.advance_choices(self.customer.name, self.unit.name, self.company)], [1, 2])

	def test_pay_ahead_tampered_amount_is_refused(self):
		for bad in (1, 22999.99, 23000.01, 500000):
			with self.assertRaises(frappe.ValidationError, msg=bad):
				sessions.amount_for(self.customer.name, self.unit.name, "ahead", bad)
		self.assertEqual(sessions.amount_for(self.customer.name, self.unit.name, "ahead", 46000), 46000)

	def test_you_cannot_pay_ahead_while_owing(self):
		self.bill(0)
		with self.assertRaises(frappe.ValidationError):
			sessions.amount_for(self.customer.name, self.unit.name, "ahead", 23000)

	def test_custom_amount_limits(self):
		self.bill(1, amount=5000)
		for bad in (999, 5000.01, None, ""):
			with self.assertRaises(frappe.ValidationError, msg=bad):
				sessions.amount_for(self.customer.name, self.unit.name, "custom", bad)
		self.assertEqual(sessions.amount_for(self.customer.name, self.unit.name, "custom", 1000), 1000)
		self.settings(min_custom_payment=2000)
		with self.assertRaises(frappe.ValidationError):
			sessions.amount_for(self.customer.name, self.unit.name, "custom", 1500)

	def test_restore_option_only_when_suspended_and_it_is_the_threshold_rounded_up(self):
		with patch("estate_ops.billing.reminders.send_suspended"):
			for ago in (2, 1, 0):
				self.bill(ago, amount=1001)
			suspension.evaluate_unit(self.unit.name)
		opts = {o["purpose"]: o for o in sessions.pay_options(self.customer.name, self.unit.name)["options"]}
		self.assertEqual(opts["restore"]["amount"], 1502)  # 50% of 3003 = 1501.5, rounded up to the naira

	def test_a_session_keeps_the_amounts_it_was_issued_with(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		self.settings(gateway_surcharge_percent=0)
		txn.reload()
		self.assertEqual(txn.gross_amount, 10109.0)
		self.assertEqual(json.loads(txn.settings_snapshot)["percent"], 1)
		self.assertTrue(processing._consistent(txn))

	def test_session_record_and_mock_transfer_account(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		self.assertEqual((txn.status, txn.environment, txn.payment_mode, txn.customer, txn.unit), ("PENDING", "sandbox", "Demo", self.customer.name, self.unit.name))
		self.assertTrue(txn.our_ref.startswith(frappe.db.get_value("Company", self.company, "abbr").upper() + "-"))  # the tenant's prefix
		self.assertTrue(txn.dva_account_number.startswith("9100"))
		self.assertIn("MOCK", txn.dva_account_name)
		self.assertGreater(txn.expires_at, now_datetime())
		self.assertEqual((txn.net_amount, txn.base_fee, txn.fee_vat, txn.gross_amount), (10000, 101.4, 7.6, 10109.0))

	def test_transfer_window_is_configurable(self):
		self.bill(0)
		self.settings(transfer_session_minutes=15)  # the minimum
		txn = self.session("everything")
		self.assertLess((txn.expires_at - now_datetime()).total_seconds(), 16 * 60)
		self.assertGreater((txn.expires_at - now_datetime()).total_seconds(), 14 * 60)

	def test_double_click_reuses_the_live_session(self):
		self.bill(0)
		first = self.session("everything")
		with patch("estate_ops.payments.paystack.PaystackAdapter.create_transfer_session") as issue:
			again = sessions.start_session(self.customer.name, self.unit.name, "everything", user=self.last_user)
		self.assertEqual(again.name, first.name)
		issue.assert_not_called()  # no second transfer account burned

	def test_no_payments_email_and_no_real_email_is_an_error(self):
		self.bill(0)
		self.settings(payments_fallback_email=None)
		with self.assertRaises(frappe.ValidationError):
			self.session("everything")

	def test_another_customers_unit_is_refused(self):
		other = make_customer(f"Other {frappe.generate_hash(length=6)}")
		self.mode("Demo", [self.user()])
		with self.assertRaises(frappe.PermissionError):
			sessions.start_session(other.name, self.unit.name, "everything", user=self.user("Estate Administrator"))  # a real user, not Administrator


# --- the webhook and posting the payment --------------------------------------------------------------
class TestWebhook(Base):
	def test_the_raw_event_is_stored_as_received(self):
		self.bill(0)
		txn = self.session("everything")
		_, payload = self.pay(txn)
		event = frappe.get_doc("Gateway Event", {"merchant_reference": txn.our_ref})
		self.assertEqual(json.loads(event.raw_payload), payload)
		self.assertEqual((event.event_status, event.processed, event.gateway_account), ("SUCCESS", 1, self.account.name))

	def test_a_verified_event_for_an_unknown_reference_is_acknowledged(self):
		ref = frappe.db.get_value("Company", self.company, "abbr").upper() + "-NOPE-20261112100000-abcde"
		code, detail = forward({"event": "charge.success", "data": {"id": 1, "reference": ref, "amount": 100, "currency": "NGN", "status": "success"}})
		self.assertEqual((code, detail), (200, "unknown reference"))
		event = frappe.get_doc("Gateway Event", {"merchant_reference": ref})
		self.assertEqual((event.verified, event.process_result), (1, "unknown reference"))  # stored raw

	def test_unsigned_or_stale_events_are_refused(self):
		self.bill(0)
		txn = self.session("everything")
		payload = {"event": "charge.success", "data": {"id": 2, "reference": txn.our_ref, "amount": 100, "currency": "NGN", "status": "success"}}
		self.assertEqual(forward(payload, token="not-the-credential")[0], 404)
		self.assertEqual(forward(payload, ts=1)[0], 404)  # far outside the 5-minute window: a replay
		self.assertEqual(hooks_client.handle_event(json.dumps(payload).encode(), "", "")[0], 404)
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "PENDING")

	def test_a_foreign_prefix_is_logged_and_acknowledged(self):
		code, detail = forward({"event": "charge.success", "data": {"id": 3, "reference": "ZZQ-U1-20261112100000-abcde", "amount": 100, "status": "success"}})
		self.assertEqual((code, detail), (200, "foreign prefix, logged"))
		self.assertTrue(frappe.db.exists("Gateway Event", {"merchant_reference": "ZZQ-U1-20261112100000-abcde", "event_status": processing.REJECTED}))

	def test_switching_from_sandbox_to_live_with_a_session_in_flight(self):
		inv = self.bill(0, amount=10000)
		sandbox_txn = self.session("everything")  # issued by the test account
		live = self.make_account(environment="live")
		self.settings(payment_mode="Off", active_gateway_account=live.name)  # the estate moves to live: ONLY in Estate Settings
		self.settings(payment_mode="Live")
		# the test session's payment still posts on the account that issued it, although live is now active
		self.assertEqual(self.pay(sandbox_txn, ref="PSKX2")[0], (200, "applied"))
		pe = frappe.get_doc("Payment Entry", frappe.db.get_value("Gateway Transaction", sandbox_txn.name, "payment_entry"))
		self.assertEqual((pe.gateway_account, pe.gateway_environment, pe.mode_of_payment), (self.account.name, "sandbox", "Paystack (Test)"))
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 0)
		self.bill(1, amount=5000)
		frappe.set_user("Administrator")
		live_txn = sessions.start_session(self.customer.name, self.unit.name, "everything", user=self.user())
		self.assertEqual((live_txn.gateway_account, live_txn.environment, live_txn.payment_mode), (live.name, "live", "Live"))
		self.assertEqual(self.pay(live_txn, ref="PSKX4")[0], (200, "applied"))
		live_pe = frappe.get_doc("Payment Entry", frappe.db.get_value("Gateway Transaction", live_txn.name, "payment_entry"))
		self.assertEqual((live_pe.mode_of_payment, live_pe.gateway_environment), ("Paystack", "live"))

	def test_duplicate_webhook_posts_once(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		_, payload = self.pay(txn, ref="SQDSAME1")
		forward(payload)  # Paystack sends it again
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "SUCCESS")
		self.assertEqual(frappe.db.count("Payment Entry", {"gateway_account": self.account.name, "gateway_reference": "SQDSAME1", "docstatus": 1}), 1)

	def test_a_webhook_during_licence_hold_posts_once_and_queues_only_the_receipt(self):
		"""Decision 6 (spec 9.2): a session issued before the cut-off is paid during hold: posted at once, exactly once,
		and the receipt is the notice queued (it is let through on hold; tests in licensing/test_hold_follow_up.py)."""
		from estate_ops.licensing import api as licence_api
		from estate_ops.licensing.test_licensing import st
		from estate_ops.whatsapp import notify

		inv = self.bill(0, amount=10000)
		txn = self.session("everything")  # before the cut-off
		queued = []
		with patch.object(licence_api, "state", return_value=st("hold")), \
				patch.object(notify, "_enqueue", side_effect=lambda method, **kw: queued.append(method)):
			(code, detail), payload = self.pay(txn, ref="PSKHOLD1")
			forward(payload)  # Paystack delivers it again
		self.assertEqual((code, detail), (200, "applied"))
		self.assertEqual(frappe.db.count("Payment Entry", {"gateway_account": self.account.name, "gateway_reference": "PSKHOLD1", "docstatus": 1}), 1)
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 0)
		self.assertEqual(queued, ["send_payment_receipt"])

	def test_payment_entry_is_unique_per_gateway_reference(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		self.pay(txn, ref="SQDONCE")
		entry = frappe.get_doc("Payment Entry", frappe.db.get_value("Gateway Transaction", txn.name, "payment_entry"))
		clone = frappe.copy_doc(entry)
		with self.assertRaises(frappe.ValidationError):
			clone.insert(ignore_permissions=True)

	def test_posting_the_payment_entry(self):
		inv = self.bill(0, amount=10000)
		txn = self.session("everything")
		self.pay(txn, ref="SQDPOST")
		txn.reload()
		pe = frappe.get_doc("Payment Entry", txn.payment_entry)
		self.assertEqual((pe.docstatus, pe.party, pe.paid_amount, pe.mode_of_payment), (1, self.customer.name, 10109.0, "Paystack (Test)"))
		self.assertEqual((pe.gateway_account, pe.gateway_environment, pe.gateway_reference, pe.gateway_payment_mode, pe.gateway_transaction), (self.account.name, "sandbox", "SQDPOST", "Demo", txn.name))
		self.assertEqual([(r.reference_name, r.allocated_amount) for r in pe.references], [(inv.name, 10000)])
		self.assertEqual(pe.unallocated_amount, 0)
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 0)
		self.assertEqual((txn.status, txn.squad_transaction_ref, txn.sender_name), ("SUCCESS", "SQDPOST", "A PAYER"))
		clearing = frappe.db.get_value("Estate Payment Gateway Company", {"parent": self.account.name, "company": self.company}, "clearing_account")
		self.assertEqual(pe.paid_to, clearing)

	def test_surcharge_goes_to_its_own_accounts_and_never_reduces_the_balance(self):
		inv = self.bill(0, amount=10000)
		txn = self.session("everything")
		self.pay(txn)
		txn.reload()
		gl = {r.account: (r.debit, r.credit) for r in frappe.get_all("GL Entry", filters={"voucher_no": txn.payment_entry, "is_cancelled": 0}, fields=["account", "debit", "credit"])}
		clearing = frappe.db.get_value("Estate Payment Gateway Company", {"parent": self.account.name, "company": self.company}, "clearing_account")
		recovered = frappe.db.get_value("Account", {"company": self.company, "account_name": accounting.RECOVERED}, "name")
		vat = frappe.db.get_value("Account", {"company": self.company, "account_name": accounting.VAT}, "name")
		self.assertEqual(gl[clearing], (10109.0, 0))  # all the money that arrived
		self.assertEqual(gl[recovered], (0, 101.4))
		self.assertEqual(gl[vat], (0, 7.6))
		lawma_payable = [a for a in gl if "LAWMA Fees Payable" in a]
		self.assertEqual(lawma_payable, [])
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 0)  # the invoice was reduced by the net only
		self.assertEqual(credit_mod.credit(self.customer.name), 0)  # the surcharge did not become credit

	def test_a_surcharge_free_payment_posts_without_deductions(self):
		frappe.db.set_value("Estate Payment Gateway", self.account.name, {"fee_percent": 0, "fee_flat": 0})  # the account's schedule: no fee
		self.bill(0, amount=10000)
		txn = self.session("everything")
		self.pay(txn)
		pe = frappe.get_doc("Payment Entry", frappe.db.get_value("Gateway Transaction", txn.name, "payment_entry"))
		self.assertEqual((pe.paid_amount, len(pe.deductions)), (10000, 0))

	def test_status_endpoint_returns_only_the_status(self):
		self.bill(0)
		txn = self.session("everything")
		with patch.object(pay_portal, "_resolve", return_value=(self.customer.name, "Guest")):
			out = pay_portal.status(txn.our_ref)
		self.assertEqual(set(out), {"status", "seconds_left"})
		blob = json.dumps(out)
		self.assertNotIn(txn.dva_account_number, blob)

	def test_mismatch_then_the_correct_transfer(self):
		inv = self.bill(0, amount=10000)
		txn = self.session("everything")
		(code, detail), _ = self.pay(txn, amount=9000)
		self.assertEqual((code, detail), (200, "mismatch recorded"))
		txn.reload()
		self.assertEqual((txn.status, txn.mismatch_amount, txn.payment_entry), ("MISMATCH", 9000, None))
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 10000)  # nothing posted
		self.assertGreater(txn.expires_at, now_datetime())  # the session stays live
		self.assertEqual(sessions.start_session(self.customer.name, self.unit.name, "everything", user=self.last_user).name, txn.name)  # and is reused
		(code, detail), _ = self.pay(txn)
		self.assertEqual((code, detail), (200, "applied"))
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "SUCCESS")
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 0)

	def test_exact_match_no_tolerance(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		(code, detail), _ = self.pay(txn, amount=txn.gross_amount + 0.01)
		self.assertEqual(detail, "mismatch recorded")

	def test_a_failed_charge_is_recorded_posts_nothing_and_the_session_stays_open(self):
		inv = self.bill(0)
		txn = self.session("everything")
		self.assertEqual(self.pay(txn, status="FAILED")[0], (200, "rejected recorded"))  # charge.failed, confirmed by verify
		row = frappe.db.get_value("Gateway Transaction", txn.name, ["status", "payment_entry"], as_dict=True)
		self.assertEqual((row.status, row.payment_entry), ("MISMATCH", None))  # open: the payer can try again on it
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 1000)
		self.assertEqual(sessions.start_session(self.customer.name, self.unit.name, "everything", user=self.last_user).name, txn.name)

	def test_lawma_only_pays_only_lawma(self):
		estate = self.bill(2, amount=1000)
		lawma = self.bill(1, kind="LAWMA", amount=700)
		txn = self.session("lawma")
		self.pay(txn)
		self.assertEqual(frappe.db.get_value("Sales Invoice", lawma.name, "outstanding_amount"), 0)
		self.assertEqual(frappe.db.get_value("Sales Invoice", estate.name, "outstanding_amount"), 1000)  # the older estate invoice is untouched

	def test_pay_another_amount_goes_oldest_estate_first_then_lawma(self):
		old, new = self.bill(2, amount=1000), self.bill(1, amount=1000)
		lawma = self.bill(3, kind="LAWMA", amount=700)
		txn = self.session("custom", amount=1500)
		self.pay(txn)
		out = lambda i: frappe.db.get_value("Sales Invoice", i.name, "outstanding_amount")
		self.assertEqual((out(old), out(new), out(lawma)), (0, 500, 700))

	def test_the_chosen_invoices_are_paid_even_if_one_was_settled_meanwhile(self):
		a, b = self.bill(2, amount=1000), self.bill(1, amount=1000)
		txn = self.session("everything")
		from estate_ops.utils.estate_test_fixtures import pay_invoice

		pay_invoice(a, 1000)  # paid by some other route while the transfer was pending
		self.pay(txn)
		pe = frappe.get_doc("Payment Entry", frappe.db.get_value("Gateway Transaction", txn.name, "payment_entry"))
		self.assertEqual([(r.reference_name, r.allocated_amount) for r in pe.references], [(b.name, 1000)])
		self.assertEqual(pe.unallocated_amount, 1000)  # the part that no longer had an invoice stays as credit
		self.assertEqual(frappe.db.get_value("Sales Invoice", b.name, "outstanding_amount"), 0)

	def test_restore_threshold_restores_a_suspended_unit(self):
		with patch("estate_ops.billing.reminders.send_suspended"), patch("estate_ops.billing.reminders.send_restored") as restored:
			for ago in (2, 1, 0):
				self.bill(ago, amount=1000)
			self.assertEqual(suspension.evaluate_unit(self.unit.name), "suspended")
			txn = self.session("restore")
			self.assertEqual(txn.net_amount, 1500)
			self.pay(txn)
		self.assertEqual(status_mod.open_suspension(self.unit.name), None)
		self.assertEqual(frappe.db.get_value("Unit Suspension", {"unit": self.unit.name}, "status"), "Restored")
		restored.assert_called_once()
		self.assertTrue(frappe.db.exists("Sales Invoice", {"customer": self.customer.name, "docstatus": 1, "outstanding_amount": [">", 0]}))  # still owes the rest

	def test_pay_ahead_posts_credit_equal_to_the_net_only(self):
		self.add_credit(5000)
		txn = self.session("ahead", amount=18000)
		self.pay(txn)
		pe = frappe.get_doc("Payment Entry", frappe.db.get_value("Gateway Transaction", txn.name, "payment_entry"))
		self.assertEqual((len(pe.references), pe.unallocated_amount), (0, 18000))
		self.assertEqual(credit_mod.credit(self.customer.name), 23000)  # exactly one month, the surcharge excluded

	def test_pay_ahead_does_not_grab_another_units_invoices(self):
		other_unit = make_unit(self.company, unit_type="Standalone", building_type="Standalone")
		make_invoice(self.company, self.customer.name, other_unit.name, first_of(0), 3000)
		txn = self.session("ahead", amount=23000)
		self.pay(txn)
		self.assertEqual(frappe.db.get_value("Sales Invoice", {"unit": other_unit.name}, "outstanding_amount"), 3000)

	def test_a_tampered_session_is_not_posted(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		frappe.db.set_value("Gateway Transaction", txn.name, "gross_amount", 9000.0)  # someone edits the amount
		(code, detail), _ = self.pay(txn, amount=9000)
		self.assertEqual((code, detail), (500, "needs review"))
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "NEEDS_REVIEW")

	def test_posting_failure_is_needs_review_then_retried_from_the_stored_event(self):
		inv = self.bill(0, amount=10000)
		txn = self.session("everything")
		with patch("estate_ops.payments.processing.post_payment_entry", side_effect=RuntimeError("ledger locked")):
			(code, _), _ = self.pay(txn, ref="SQDRETRY")
		self.assertEqual(code, 500)
		row = frappe.db.get_value("Gateway Transaction", txn.name, ["status", "retry_count", "last_error"], as_dict=True)
		self.assertEqual((row.status, row.retry_count), ("NEEDS_REVIEW", 1))
		self.assertIn("ledger locked", row.last_error)
		self.assertEqual(frappe.db.get_value("Gateway Event", {"merchant_reference": txn.our_ref}, "processed"), 0)  # the event is kept
		jobs.retry_unposted()
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "SUCCESS")
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 0)

	def test_staff_alerts_go_out_even_when_the_notifications_switch_is_off(self):
		manager = self.user("System Manager")
		frappe.db.set_value("User", manager, "email", f"sm.{frappe.generate_hash(length=5)}@example.com")
		self.settings(notifications_enabled=0)
		doc = frappe.get_doc("Estate Payment Gateway", self.account.name)
		doc.mock_mode = 0  # a change staff are told about
		with patch("frappe.sendmail") as mail:
			doc.save(ignore_permissions=True)
			self.mode("Demo")  # a mode change too
		recipients = [r for c in mail.call_args_list for r in c.kwargs["recipients"]]
		self.assertIn(frappe.db.get_value("User", manager, "email"), recipients)
		self.assertGreaterEqual(mail.call_count, 2)

	def test_dead_letter_after_five_tries_emails_system_managers_with_the_switch_off(self):
		self.bill(0)
		txn = self.session("everything")
		self.settings(notifications_enabled=0)  # a staff alert: sent regardless
		with patch("estate_ops.payments.processing.post_payment_entry", side_effect=RuntimeError("nope")), patch("estate_ops.payments.gateway.email_system_managers") as mail:
			self.pay(txn)
			for _ in range(4):
				jobs.retry_unposted()
			self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "retry_count"), 5)
			jobs.retry_unposted()  # no sixth attempt
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "retry_count"), 5)
		mail.assert_called_once()

	def test_switching_accounts_while_a_session_is_pending_still_posts_it(self):
		inv = self.bill(0, amount=10000)
		txn = self.session("everything")
		live = self.make_account(environment="live")
		self.settings(payment_mode="Off", active_gateway_account=live.name)  # the estate has moved on
		(code, detail), _ = self.pay(txn)  # the payment on the session's own (old) account
		self.assertEqual((code, detail), (200, "applied"))
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 0)
		self.assertEqual(frappe.db.get_value("Payment Entry", frappe.db.get_value("Gateway Transaction", txn.name, "payment_entry"), "gateway_account"), self.account.name)

	def test_off_still_processes_webhooks_for_sessions_already_issued(self):
		self.bill(0)
		txn = self.session("everything")
		self.mode("Off")
		self.assertEqual(self.pay(txn)[0], (200, "applied"))

	def test_sandbox_and_live_payments_are_labelled(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		self.pay(txn)
		sandbox_pe = frappe.get_doc("Payment Entry", frappe.db.get_value("Gateway Transaction", txn.name, "payment_entry"))
		self.assertEqual((sandbox_pe.mode_of_payment, sandbox_pe.gateway_environment, sandbox_pe.gateway_payment_mode), ("Paystack (Test)", "sandbox", "Demo"))
		live = self.make_account(environment="live")
		self.settings(active_gateway_account=live.name, payment_mode="Live")
		self.bill(1, amount=10000)
		frappe.set_user("Administrator")
		live_txn = sessions.start_session(self.customer.name, self.unit.name, "everything", user=self.user())
		self.assertEqual(self.pay(live_txn, ref="LIVE1")[0][0], 200)
		live_pe = frappe.get_doc("Payment Entry", frappe.db.get_value("Gateway Transaction", live_txn.name, "payment_entry"))
		self.assertEqual((live_pe.mode_of_payment, live_pe.gateway_environment, live_pe.gateway_payment_mode), ("Paystack", "live", "Live"))
		self.assertNotEqual(live_pe.paid_to, sandbox_pe.paid_to)  # sandbox money never lands in the live clearing account

	def test_receipt_shows_the_breakdown_and_the_demo_banner(self):
		from estate_ops.portal import documents

		self.bill(0, amount=10000)
		txn = self.session("everything")
		self.pay(txn)
		data = documents.receipt_data(frappe.db.get_value("Gateway Transaction", txn.name, "payment_entry"))
		self.assertEqual(data["breakdown"]["net"], "₦10,000")
		self.assertEqual((data["breakdown"]["fee"], data["breakdown"]["vat"], data["breakdown"]["gross"]), ("₦101.40", "₦7.60", "₦10,109"))
		html = documents.receipt_html(data)
		self.assertIn("Total transferred", html)
		self.assertIn("DEMO - no real money", html)

	def test_receipt_message_states_the_amount_paid_not_the_total_transferred(self):
		from estate_ops.whatsapp import notify

		self.bill(0, amount=10000)
		txn = self.session("everything")
		self.pay(txn)
		with patch.object(notify, "customer_recipient", return_value=("CONTACT-1", self.company)), patch.object(notify, "send") as send:
			notify.send_payment_receipt(frappe.db.get_value("Gateway Transaction", txn.name, "payment_entry"))
		self.assertEqual(send.call_args.args[3][0], notify.money(10000, "NGN"))


# --- rejected webhooks: recorded, not logged as errors; a burst alerts once -------------------------------------------------
class TestPortalApi(Base):
	def live(self):
		live = self.make_account(environment="live")
		self.settings(active_gateway_account=live.name, payment_mode="Live")
		return live

	def token(self):
		from estate_ops.portal import paylink

		return paylink.make_token(self.customer.name)

	def test_token_link_pays_in_live_mode_as_a_guest(self):
		self.bill(0, amount=10000)
		self.live()
		frappe.set_user("Guest")
		quote = pay_portal.quote(self.unit.name, "everything", token=self.token())
		self.assertEqual((quote["net"], quote["base_fee"], quote["vat"], quote["gross"]), (10000, 101.4, 7.6, 10109.0))
		session = pay_portal.confirm(self.unit.name, "everything", token=self.token())
		self.assertEqual((session["status"], session["gross"], session["net"], session["banner"]), ("PENDING", 10109.0, 10000, None))
		self.assertTrue(session["account_number"])
		self.assertEqual(pay_portal.status(session["ref"], token=self.token())["status"], "PENDING")

	def test_demo_mode_is_not_offered_on_a_token_link_nobody_is_linked_to(self):
		self.bill(0)
		self.mode("Demo", [self.user()])
		frappe.set_user("Guest")
		self.assertFalse(pay_portal.page_state(self.customer.name, self.token())["available"])
		with self.assertRaises(frappe.ValidationError):
			pay_portal.confirm(self.unit.name, "everything", token=self.token())

	def test_demo_token_link_shows_pay_only_when_the_customer_is_linked_to_a_demo_tester(self):
		self.bill(0)
		tester, other_tester = self.user(), self.user()
		self.mode("Demo", [tester])
		other = make_customer(f"Elsewhere {frappe.generate_hash(length=5)}")
		other_unit = make_unit(self.company, unit_type="Standalone", building_type="Standalone")
		frappe.db.set_value("Unit", other_unit.name, "occupant", other.name)
		make_invoice(self.company, other.name, other_unit.name, first_of(0), 500)
		from estate_ops.portal import paylink

		def linked(user):
			return [{"customer": self.customer.name, "contact": "C", "kind": "Resident"}] if user == tester else []

		frappe.set_user("Guest")
		with patch("estate_ops.portal.accounts.accounts_for_user", side_effect=linked):
			mine = pay_portal.page_state(self.customer.name, self.token())
			self.assertEqual((mine["available"], mine["banner"]), (True, "DEMO - no real money"))
			self.assertEqual(pay_portal.confirm(self.unit.name, "everything", token=self.token())["banner"], "DEMO - no real money")
			theirs = pay_portal.page_state(other.name, paylink.make_token(other.name))
			self.assertFalse(theirs["available"])  # a link for anyone not linked to a tester shows nothing
			with self.assertRaises(frappe.ValidationError):
				pay_portal.confirm(other_unit.name, "everything", token=paylink.make_token(other.name))
		self.mode("Demo", [other_tester])  # a tester who is linked to nobody
		with patch("estate_ops.portal.accounts.accounts_for_user", side_effect=linked):
			self.assertFalse(pay_portal.page_state(self.customer.name, self.token())["available"])

	def test_expired_or_forged_links_are_refused(self):
		from estate_ops.portal import paylink

		self.bill(0)
		self.live()
		frappe.set_user("Guest")
		old = paylink.make_token(self.customer.name, now=1_000_000)
		for bad in (old, "garbage", None):
			with self.assertRaises(frappe.PermissionError):
				pay_portal.quote(self.unit.name, "everything", token=bad)
		with self.assertRaises(frappe.PermissionError):
			pay_portal.quote(self.unit.name, "everything")  # no token and not logged in

	def test_a_link_cannot_reach_another_customers_unit_or_session(self):
		self.bill(0)
		self.live()
		stranger = make_customer(f"Stranger {frappe.generate_hash(length=5)}")
		stranger_unit = make_unit(self.company, unit_type="Standalone", building_type="Standalone")
		from estate_ops.portal import paylink

		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			pay_portal.confirm(stranger_unit.name, "everything", token=self.token())
		mine = pay_portal.confirm(self.unit.name, "everything", token=self.token())
		self.assertEqual(pay_portal.status(mine["ref"], token=paylink.make_token(stranger.name))["status"], "unknown")

	def test_logged_in_residents_use_their_own_account(self):
		self.bill(0)
		tester = self.user()
		self.mode("Demo", [tester])
		frappe.set_user(tester)
		with patch("estate_ops.portal.accounts.require_account", return_value={"customer": self.customer.name}):
			state = pay_portal.page_state(self.customer.name)
			self.assertEqual((state["available"], state["banner"]), (True, "DEMO - no real money"))
			self.assertEqual(pay_portal.confirm(self.unit.name, "everything", customer=self.customer.name)["banner"], "DEMO - no real money")

	def test_the_widget_renders_the_options_and_the_demo_banner(self):
		from estate_ops.utils.money import naira as fmt

		self.bill(1, amount=5000)
		tester = self.user()
		self.mode("Demo", [tester])
		frappe.set_user(tester)
		state = pay_portal.page_state(self.customer.name)
		html = frappe.render_template(
			"templates/includes/estate_pay_screen.html",
			{"gateway": state, "owed": 5000, "credit_text": "", "choices": [], "customer": self.customer.name, "naira": fmt, "csrf_token": "tok",
			 "payment": {"type": "none"}},
		)
		for text in ("Pay online", "DEMO - no real money", "Pay everything owed", "Pay another amount", "Total to pay", "Payment processing fee"):
			self.assertIn(text, html)
		off = frappe.render_template(
			"templates/includes/estate_pay_screen.html",
			{"gateway": {"available": False}, "owed": 5000, "credit_text": "", "choices": [], "customer": self.customer.name, "naira": fmt, "csrf_token": "tok", "payment": {"type": "none"}},
		)
		self.assertNotIn("Pay online", off)  # Off: the old screen, no Pay button anywhere
		self.assertIn("Online payment isn't available on this account yet", off)  # and never the estate's bank account


# --- the missed-webhook job: verify through estavo-hooks ------------------------------------------------------------
class TestJobs(Base):
	def expire(self, txn, minutes=10):
		frappe.db.set_value("Gateway Transaction", txn.name, "expires_at", add_to_date(now_datetime(), minutes=-minutes))

	def test_a_missed_payment_is_found_and_posted_by_the_check(self):
		inv = self.bill(0, amount=10000)
		txn = self.session("everything")
		self.expire(txn)
		paystack.MOCK_VERIFY[txn.our_ref] = verified(txn, ref="PSKLATE")
		jobs.expire_and_query()
		txn.reload()
		self.assertEqual((txn.status, txn.squad_transaction_ref), ("SUCCESS", "PSKLATE"))  # the same path as the webhook
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 0)

	def test_a_wrong_amount_is_flagged_never_posted(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		self.expire(txn)
		paystack.MOCK_VERIFY[txn.our_ref] = verified(txn, amount=500)
		with patch("frappe.sendmail") as mail:
			jobs.expire_and_query()
			jobs.expire_and_query()  # a second run does not mail again
		txn.reload()
		self.assertEqual(txn.status, "NEEDS_REVIEW")
		self.assertFalse(txn.payment_entry)
		self.assertLessEqual(mail.call_count, 1)

	def test_a_payment_already_recorded_is_never_posted_twice(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		self.pay(txn, ref="PSKONCE")
		frappe.db.set_value("Gateway Transaction", txn.name, "status", "PENDING")  # as if the status had not been saved
		self.expire(txn)
		jobs.expire_and_query()
		self.assertEqual(frappe.db.count("Payment Entry", {"gateway_transaction": txn.name, "docstatus": 1}), 1)

	def test_no_payment_means_expired_and_a_session_inside_its_grace_is_left(self):
		self.bill(0)
		old, fresh = self.session("everything"), None
		self.expire(old)
		paystack.MOCK_VERIFY[old.our_ref] = verified(old, status="abandoned")
		jobs.expire_and_query()
		self.assertEqual(frappe.db.get_value("Gateway Transaction", old.name, "status"), "EXPIRED")
		fresh = self.session("everything")  # (not pay ahead: the bill is still owed)
		self.expire(fresh, minutes=2)  # within the 5-minute grace
		paystack.MOCK_VERIFY[fresh.our_ref] = verified(fresh, status="abandoned")
		jobs.expire_and_query()
		self.assertEqual(frappe.db.get_value("Gateway Transaction", fresh.name, "status"), "PENDING")

	def test_when_the_gateway_cannot_be_reached_a_session_is_not_wrongly_expired(self):
		self.bill(0)
		txn = self.session("everything")
		self.expire(txn)
		with patch("estate_ops.payments.paystack.PaystackAdapter.query_reference", side_effect=GatewayError("estavo-hooks unreachable")):
			stats = jobs.reconcile(self.company)
		self.assertFalse(stats["reachable"])
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "PENDING")

	def test_the_payers_return_from_checkout_verifies_at_once(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		paystack.MOCK_VERIFY[txn.our_ref] = verified(txn, ref="PSKBACK")
		with patch.object(pay_portal, "_resolve", return_value=(self.customer.name, "Guest")):
			out = pay_portal.returned(txn.our_ref, customer=self.customer.name)
		self.assertEqual(out, {"status": "SUCCESS"})  # posted at once, before any webhook (not yet expired: verify still posts)

	def test_daily_report_lists_expired_and_open_sessions_to_the_finance_office(self):
		self.settings(notifications_enabled=1)
		self.bill(0)
		txn = self.session("everything")
		processing.set_status(txn.name, "EXPIRED", "test", resolved_on=now_datetime())
		with patch.object(jobs, "accountant_emails", return_value=["finance@example.com"]), patch("frappe.sendmail") as mail:
			jobs.daily_report()
		self.assertTrue(any(txn.name in str(c.kwargs.get("message")) for c in mail.call_args_list))


class TestSharesAndFees(Base):
	def test_both_shares_are_recorded_and_paystacks_fee_booked_out_of_settlement(self):
		inv = self.bill(0, amount=10000)
		txn = self.session("everything")
		self.pay(txn, ref="PSKSPLIT")
		paystack.record_share(txn.our_ref, {"paystack_fee": 15163, "flexsource_share": 0, "estate_share": 995704})
		journal = accounting.book_shares(txn.name)
		txn.reload()
		self.assertEqual((txn.paystack_fee, txn.flexsource_fee, txn.estate_share), (151.63, 0, 9957.04))
		self.assertEqual(txn.fees_journal, journal)
		clearing = frappe.db.get_value("Estate Payment Gateway Company", {"parent": self.account.name, "company": self.company}, "clearing_account")
		gl = {r.account: (r.debit, r.credit) for r in frappe.get_all("GL Entry", filters={"voucher_no": journal, "is_cancelled": 0}, fields=["account", "debit", "credit"])}
		self.assertEqual(gl[clearing], (0, 151.63))  # settlement account now holds what Paystack pays the estate
		self.assertEqual(accounting.book_shares(txn.name), journal)  # once only
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 0)  # fees never touch what the unit owed

	def test_the_statement_shows_gross_fees_and_net(self):
		from estate_ops.estate_ops.report.collections_and_fees import collections_and_fees as report

		def this_month():  # (sessions commit, so the shared test estate holds earlier tests' payments: compare before and after)
			_, rows = report.execute({"company": self.company})
			row = rows[-1] if rows else frappe._dict(gross=0, paystack_fee=0, net=0)
			return [round(flt(row.get(k)), 2) for k in ("gross", "paystack_fee", "net")]

		before = this_month()
		self.bill(0, amount=10000)
		txn = self.session("everything")
		self.pay(txn)
		paystack.record_share(txn.our_ref, {"paystack_fee": 15163, "flexsource_share": 0, "estate_share": 995704})
		self.assertEqual([round(a - b, 2) for a, b in zip(this_month(), before)], [10109.0, 151.63, 9957.04])


class TestHooksClient(Base):
	def test_a_card_payment_goes_to_the_hosted_checkout_with_the_tenants_prefix_and_cards_only(self):
		self.bill(0, amount=10000)
		self.account.db_set("mock_mode", 0)
		sent = {}

		def fake_call(method, path, body=None):
			sent.update(method=method, path=path, body=body)
			return {"authorization_url": "https://checkout.paystack.com/abc", "reference": body["reference"]}

		with patch.object(hooks_client, "call", side_effect=fake_call):
			txn = self.session("everything", method="card")
		self.assertEqual((sent["method"], sent["path"]), ("POST", "/v1/initialize"))
		self.assertEqual(sent["body"]["channels"], ["card"])
		self.assertEqual(sent["body"]["account_environment"], "sandbox")  # estavo-hooks checks it against the tenant's
		self.assertEqual(sent["body"]["flexsource_fee_kobo"], 0)  # company-paid
		self.assertEqual(sent["body"]["amount_kobo"], 1010900)
		self.assertTrue(sent["body"]["reference"].startswith(frappe.db.get_value("Company", self.company, "abbr").upper() + "-"))
		self.assertEqual((txn.checkout_url, txn.dva_account_number), ("https://checkout.paystack.com/abc", None))

	def test_pay_with_transfer_shows_a_one_time_account_on_our_page(self):
		self.bill(0, amount=10000)
		self.account.db_set("mock_mode", 0)
		sent = {}

		def fake_call(method, path, body=None):
			sent.update(method=method, path=path, body=body)
			return {"reference": body["reference"], "account_number": "1260482864", "account_name": "PAYSTACK CHECKOUT", "bank": "Test Bank",
			        "expires_at": "2099-01-01T00:00:00.000Z", "status": "pending_bank_transfer"}

		with patch.object(hooks_client, "call", side_effect=fake_call):
			txn = self.session("everything")  # the default is the transfer
		self.assertEqual((sent["method"], sent["path"]), ("POST", "/v1/transfer"))
		self.assertEqual(sent["body"]["amount_kobo"], 1010900)
		self.assertEqual(sent["body"]["account_environment"], "sandbox")
		self.assertNotIn("channels", sent["body"])
		self.assertRegex(sent["body"]["expires_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
		self.assertEqual((txn.dva_account_number, txn.dva_account_name, txn.dva_bank, txn.checkout_url),
		                 ("1260482864", "PAYSTACK CHECKOUT", "Test Bank", None))
		view = pay_portal._session_view(txn)
		self.assertEqual((view["account_number"], view["bank"], view["checkout_url"], view["gross"]), ("1260482864", "Test Bank", None, 10109.0))

	def test_the_account_never_outlives_what_paystack_says(self):
		self.bill(0, amount=10000)
		self.account.db_set("mock_mode", 0)
		soon = (now_datetime() - timedelta(hours=1) + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")  # 5 min ahead, as UTC

		def fake_call(method, path, body=None):
			return {"account_number": "1", "account_name": "A", "bank": "B", "expires_at": soon}

		with patch.object(hooks_client, "call", side_effect=fake_call):
			txn = self.session("everything")
		left = (get_datetime(txn.expires_at) - now_datetime()).total_seconds()
		self.assertLess(left, 15 * 60)  # Paystack's earlier time wins over our 40 minutes

	def test_card_and_transfer_sessions_are_kept_apart(self):
		self.bill(0, amount=10000)
		self.account.db_set("mock_mode", 0)

		def fake_call(method, path, body=None):
			if path == "/v1/transfer":
				return {"account_number": "1260482864", "account_name": "A", "bank": "B", "expires_at": "2099-01-01T00:00:00Z"}
			return {"authorization_url": "https://checkout.paystack.com/c", "reference": body["reference"]}

		with patch.object(hooks_client, "call", side_effect=fake_call) as call:
			card = self.session("everything", method="card")
			transfer = self.session("everything", method="transfer")
			again = self.session("everything", method="transfer")
			card_again = self.session("everything", method="card")
		self.assertNotEqual(card.name, transfer.name)
		self.assertEqual((again.name, card_again.name), (transfer.name, card.name))  # each reused for its own method only
		self.assertEqual([c.args[1] for c in call.call_args_list], ["/v1/initialize", "/v1/transfer"])

	def test_a_transfer_the_gateway_refuses_is_recorded_as_failed(self):
		self.bill(0)
		self.account.db_set("mock_mode", 0)
		with patch.object(hooks_client, "call", side_effect=hooks_client.HooksError("Paystack gave no transfer account (failed: x)")):
			with self.assertRaises(frappe.ValidationError):
				self.session("everything")
		self.assertTrue(frappe.db.exists("Gateway Transaction", {"customer": self.customer.name, "status": "FAILED"}))

	def test_a_payment_without_a_subaccount_records_the_split_note(self):
		"""Test mode while Paystack KYC is pending (spec 6, phase 3b): estavo-hooks says the split was skipped; the session keeps it."""
		self.bill(0, amount=10000)
		self.account.db_set("mock_mode", 0)

		def fake_call(method, path, body=None):
			return {"account_number": "1260482864", "account_name": "A", "bank": "B", "expires_at": "2099-01-01T00:00:00Z",
			        "split_note": "split skipped (no subaccount, test)"}

		with patch.object(hooks_client, "call", side_effect=fake_call):
			txn = self.session("everything")
		self.assertEqual(txn.split_note, "split skipped (no subaccount, test)")
		with patch.object(hooks_client, "call", side_effect=lambda m, p, b=None: {"account_number": "2", "account_name": "A", "bank": "B", "expires_at": "2099-01-01T00:00:00Z"}):
			self.bill(0, amount=5000)
			other = self.session("everything")
		self.assertFalse(other.split_note)

	def test_a_refused_session_is_recorded_as_failed(self):
		self.bill(0)
		self.account.db_set("mock_mode", 0)
		with patch.object(hooks_client, "call", side_effect=hooks_client.HooksError("payments are closed for this estate's licence")):
			with self.assertRaises(frappe.ValidationError):
				self.session("everything")
		self.assertTrue(frappe.db.exists("Gateway Transaction", {"customer": self.customer.name, "status": "FAILED"}))

	def test_no_credential_no_calls(self):
		frappe.local.conf.pop("estavo_hooks_token", None)
		with self.assertRaises(hooks_client.HooksError):
			hooks_client.call("GET", "/v1/status")


class TestTestAndLiveOnTheSite(Base):
	"""Spec 6, phase 3b step 3: a test event never posts on a live account, nor the reverse; only ESTAVO Master sets live."""

	def test_a_live_event_for_a_test_session_is_refused_and_logged(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")  # issued by the sandbox account
		self.assertEqual(self.pay(txn, env="live")[0], (200, "environment mismatch, logged"))
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "PENDING")
		self.assertTrue(frappe.db.exists("Gateway Event", {"merchant_reference": txn.our_ref, "event_status": processing.REJECTED}))
		self.assertEqual(self.pay(txn)[0], (200, "applied"))  # the right environment still posts

	def test_a_test_event_never_posts_on_a_live_session(self):
		self.bill(0, amount=10000)
		live = self.make_account(environment="live")
		self.settings(payment_mode="Off", active_gateway_account=live.name)
		self.settings(payment_mode="Live")
		frappe.set_user("Administrator")
		txn = sessions.start_session(self.customer.name, self.unit.name, "everything", user=self.user())
		self.assertEqual(self.pay(txn, env="test")[0], (200, "environment mismatch, logged"))
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "PENDING")

	def test_the_environment_is_inside_the_signature(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		payload = {"event": "charge.success", "data": {"id": 7, "reference": txn.our_ref, "amount": 100, "currency": "NGN", "status": "success"}}
		self.assertEqual(forward(payload, env="live", signed_env="test")[0], 404)  # signed for test, claimed live
		self.assertEqual(forward(payload, env="staging")[0], 404)  # no such environment

	def test_an_unknown_reference_only_matches_accounts_of_the_events_environment(self):
		ref = frappe.db.get_value("Company", self.company, "abbr").upper() + "-NOPE-20261112100001-abcde"
		code, detail = forward({"event": "charge.success", "data": {"id": 8, "reference": ref, "amount": 100, "currency": "NGN", "status": "success"}},
		                       env="live")
		self.assertEqual((code, detail), (200, "no gateway account"))  # the site has only a sandbox account

	def test_test_connection_shows_an_environment_mismatch_in_plain_words(self):
		self.account.db_set("mock_mode", 0)
		adapter = paystack.PaystackAdapter(frappe.get_doc("Estate Payment Gateway", self.account.name))
		for status, expected in (({"environment": "live", "key": "live", "licence": "active"}, "Environment mismatch: this estate is on Paystack live"),
		                         ({"environment": "test", "key": "mismatch", "licence": "active"}, "no usable Paystack test key (mismatch)"),
		                         ({"environment": "test", "key": "test", "licence": "active", "subaccount": "ACCT_x", "subaccount_verified": True},
		                          "OK: estavo-hooks on test keys")):
			with self.subTest(status=status), patch.object(hooks_client, "call", return_value=status):
				self.assertIn(expected, adapter.test_connection())

	def test_only_the_master_puts_an_account_on_live(self):
		user = f"sm-{frappe.generate_hash(length=6)}@example.com"
		frappe.get_doc({"doctype": "User", "email": user, "first_name": "SM", "send_welcome_email": 0,
		                "roles": [{"role": "System Manager"}]}).insert(ignore_permissions=True)
		frappe.set_user(user)
		try:
			with self.assertRaises(frappe.PermissionError):
				self.make_account(environment="live")
			doc = frappe.get_doc("Estate Payment Gateway", self.make_account().name)
			doc.environment = "live"
			with self.assertRaises(frappe.PermissionError):
				doc.save(ignore_permissions=True)
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(self.make_account(environment="live").environment, "live")  # Administrator (bench) may


class TestPayPage(Base):
	def test_the_pay_page_gives_the_widget_the_sessions_csrf_token(self):
		"""The widget sends it with its POST; a signed-in resident without it got Frappe's "Invalid Request" (20 Dec 2026)."""
		import importlib

		page = importlib.import_module("estate_ops.www.my-estate.pay")
		account = {"customer": self.customer.name, "contact": self.contact.name, "kind": "Resident"}
		frappe.local.session.data.csrf_token = None  # a session that has not made one yet
		with patch("estate_ops.portal.accounts.require_account", return_value=account):
			context = page.get_context(frappe._dict())
		self.assertTrue(context.csrf_token)
		self.assertEqual(context.csrf_token, frappe.local.session.data.csrf_token)
		# and the widget reads that name for its POST header
		source = (pathlib.Path(frappe.get_app_path("estate_ops")) / "templates/includes/estate_pay_widget.html").read_text()
		self.assertIn('"X-Frappe-CSRF-Token": "{{ csrf_token }}"', source)


class TestPaystackSelfTest(Base):
	"""The "Test Paystack" button on the gateway account (spec 6, phase 3b)."""

	ANSWER = {"ok": True, "webhook_url": "https://hooks.flexsourceltd.com/paystack/webhook/test",
	          "checks": [{"name": "key", "ok": True, "detail": "Paystack accepted the secret key."},
	                     {"name": "environment", "ok": True, "detail": "The key is a test key; this estate is on test."}]}

	def press(self, user, send=0, answer=None, error=None):
		from estate_ops.estate_ops.doctype.estate_payment_gateway.estate_payment_gateway import run_paystack_test

		sent = {}

		def fake_call(method, path, body=None):
			sent.update(method=method, path=path, body=body)
			if error:
				raise hooks_client.HooksError(error)
			return answer or self.ANSWER

		with patch.object(hooks_client, "call", side_effect=fake_call), as_user(user):
			return run_paystack_test(self.account, send), sent

	def last_log(self):
		return frappe.get_all("Master Action Log", filters={"target": self.account.name}, fields=["action", "reason", "details"],
		                      order_by="creation desc", limit=1)

	def test_a_system_manager_runs_it_and_every_press_is_in_the_master_action_log(self):
		from estate_ops.test_roles import make_user

		manager = make_user(["System Manager"])
		out, sent = self.press(manager, send=1)
		self.assertTrue(out["ok"])
		self.assertEqual((sent["method"], sent["path"]), ("POST", "/v1/selftest"))
		self.assertEqual(sent["body"], {"account_environment": "sandbox", "send_webhook": True})
		log = self.last_log()[0]
		self.assertEqual((log.action, log.reason), ("Test Paystack (with test webhook)", "ok"))
		self.assertIn("key: pass", log.details)
		self.assertIn(manager, log.details)

	def test_an_estate_administrator_may_not_run_it(self):
		from estate_ops import roles
		from estate_ops.test_roles import make_user

		with self.assertRaises(frappe.PermissionError):
			self.press(make_user([roles.ADMIN]))
		self.assertFalse(self.last_log())

	def test_a_failure_is_shown_and_logged(self):
		from estate_ops.test_roles import make_user

		out, _ = self.press(make_user(["System Manager"]), error="estavo-hooks unreachable: ConnectionError")
		self.assertFalse(out["ok"])
		self.assertIn("unreachable", out["checks"][0]["detail"])
		self.assertEqual(self.last_log()[0].reason, "failed")

	def test_a_forwarded_self_test_event_posts_nothing(self):
		before = (frappe.db.count("Payment Entry"), frappe.db.count("Gateway Event"))
		for data in ({"reference": "SELFTEST-abc", "status": "success", "amount": 100},
		             {"reference": "DEM-0000001", "status": "success", "amount": 100, "metadata": {"estavo_self_test": "abc"}}):
			status, detail = forward({"event": "charge.success", "data": data})
			self.assertEqual((status, detail), (200, "self-test, ignored"))
		self.assertEqual((frappe.db.count("Payment Entry"), frappe.db.count("Gateway Event")), before)


class TestConcurrentWebhooks(IntegrationTestCase):
	def test_a_deadlocked_delivery_is_run_again(self):
		calls = []

		def flaky(account, norm, event):
			calls.append(1)
			if len(calls) == 1:
				raise frappe.QueryDeadlockError("Deadlock found when trying to get lock")
			return 200, "already resolved"

		with patch.object(processing, "_process_event", flaky), patch.object(frappe.db, "rollback") as rollback, patch("time.sleep"):
			self.assertEqual(processing.process_event(None, {"reference": "X"}, None), (200, "already resolved"))
		self.assertEqual((len(calls), rollback.call_count), (2, 1))
		with patch.object(processing, "_process_event", side_effect=frappe.QueryDeadlockError("again")), patch.object(frappe.db, "rollback"), patch("time.sleep"):
			with self.assertRaises(frappe.QueryDeadlockError):  # not for ever
				processing.process_event(None, {"reference": "X"}, None)

	def test_two_concurrent_webhooks_post_once(self):
		self.race()

	def test_two_webhooks_together_when_the_service_user_is_missing(self):
		"""Both used to create it at once and one answered with an error (found 13 Dec 2026)."""
		from estate_ops.payments import service_user

		with patch.object(service_user, "USER", f"race.{frappe.generate_hash(length=8)}@example.com"):
			self.race()

	def race(self):
		site = frappe.local.site
		make_company(COMPANY)
		tag = frappe.generate_hash(length=6)
		company = COMPANY
		setup_billing(company)
		customer = make_customer(f"Race {tag}")
		contact = make_contact("Racer", unique_phone())
		unit = make_unit(company, unit_type="Standalone", building_type="Standalone")
		add_occupant(unit, contact, customer, role="Primary Resident", is_primary=1)
		account = frappe.get_doc({"doctype": "Estate Payment Gateway", "gateway_id": f"race-paystack-{tag}", "account_name": f"Race Paystack {tag}", "environment": "sandbox", "mock_mode": 1, "enabled": 1, "companies": [{"company": company}],
			"fee_percent": 1, "fee_flat": 0, "fee_flat_waived_below": 0, "fee_cap": 1000, "fee_vat_enabled": 1, "fee_vat_percent": 7.5}).insert(ignore_permissions=True)
		invoice = make_invoice(company, customer.name, unit.name, first_of(0), 10000)
		snapshot = fees.settings_for(company)
		out = fees.compute_with(fees.to_kobo(10000), snapshot)
		txn = frappe.get_doc(
			{
				"doctype": "Gateway Transaction", "our_ref": f"{frappe.db.get_value('Company', company, 'abbr').upper()}-RACE{tag.upper()}-20261112100000-abcde", "status": "PENDING", "gateway_account": account.name, "environment": "sandbox",
				"payment_mode": "Demo", "company": company, "customer": customer.name, "unit": unit.name, "purpose": "everything",
				"allocation": json.dumps([{"invoice": invoice.name, "amount": 10000}]), "net_amount": 10000, "base_fee": naira(out["base_fee"]),
				"fee_vat": naira(out["vat"]), "gross_amount": naira(out["gross"]), "settings_snapshot": json.dumps(snapshot),
				"expires_at": add_to_date(now_datetime(), minutes=30),
			}
		).insert(ignore_permissions=True)
		data = {"id": f"PSKRACE{tag}", "reference": txn.our_ref, "amount": int(round(txn.gross_amount * 100)), "currency": "NGN", "status": "success"}
		paystack.MOCK_VERIFY[txn.our_ref] = dict(data)
		self.addCleanup(paystack.MOCK_VERIFY.clear)
		payload = {"event": "charge.success", "data": data}
		frappe.db.commit()
		results, barrier = [], threading.Barrier(2)

		def worker():
			frappe.init(site=site)
			frappe.connect()
			frappe.flags.in_test = True  # process at once, as under the test runner
			frappe.local.conf["estavo_hooks_token"] = TOKEN
			try:
				barrier.wait(timeout=20)
				results.append(forward(payload))
				frappe.db.commit()
			except Exception as e:  # surfaced by the assertions below
				results.append(("error", repr(e)))
			finally:
				frappe.destroy()

		threads = [threading.Thread(target=worker) for _ in range(2)]
		for t in threads:
			t.start()
		for t in threads:
			t.join(timeout=120)
		frappe.db.rollback()
		self.assertEqual([r for r in results if r[0] == "error"], [])  # a worker's exception, shown as it is
		self.assertEqual(sorted(r[0] for r in results), [200, 200], results)
		self.assertEqual(frappe.db.count("Payment Entry", {"gateway_account": account.name, "docstatus": 1}), 1)
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "SUCCESS")
		self.assertEqual(frappe.db.get_value("Sales Invoice", invoice.name, "outstanding_amount"), 0)
		self.assertEqual(frappe.db.count("Gateway Event", {"merchant_reference": txn.our_ref}), 2)  # both stored, one posted


# --- the Payments section of Estate Settings ----------------------------------------------------------------------
class TestEstateSettingsPayments(IntegrationTestCase):
	FIELDS = ("gateway_surcharge_percent", "gateway_surcharge_cap", "surcharge_vat_enabled", "surcharge_vat_percent", "advance_months_cap",
		"transfer_session_minutes", "min_custom_payment", "payment_mode", "demo_testers", "active_gateway_account", "payments_fallback_email", "webhook_rejection_alert_threshold")

	def test_a_labelled_payments_section_with_a_description_on_every_field(self):
		meta = frappe.get_meta("Estate Settings")
		self.assertEqual(meta.get_field("payments_section").label, "Payments")
		order = [f.fieldname for f in meta.fields]
		start = order.index("payments_section")
		for name in self.FIELDS:
			field = meta.get_field(name)
			self.assertGreater(order.index(name), start, name)
			self.assertTrue((field.description or "").strip(), f"{name} has no description")

	def test_only_a_system_manager_can_see_or_edit_the_payments_fields(self):
		meta = frappe.get_meta("Estate Settings")
		self.assertEqual({f for f in self.FIELDS if meta.get_field(f).permlevel != 1}, set())
		self.assertEqual(meta.get_field("payments_section").permlevel, 1)
		level1 = {p.role for p in meta.permissions if p.permlevel == 1 and p.write}
		self.assertEqual(level1, {"System Manager"})  # the Estate Administrator edits the rest of Estate Settings, never these

	def test_the_kingsbay_workspace_links_to_the_gateways_and_to_estate_settings(self):
		doc = frappe.get_doc("Workspace", "Kingsbay Estate")
		self.assertTrue({"Estate Settings", "Estate Payment Gateway"} <= {s.link_to for s in doc.shortcuts})
		self.assertTrue({"Estate Settings", "Estate Payment Gateway"} <= {l.link_to for l in doc.links if l.type == "Link"})


# --- ERPNext's own "Payment Gateway Account" is untouched -------------------------------------------------------------
class TestERPNextPaymentGatewayAccountIntact(IntegrationTestCase):
	DT = "Payment Gateway Account"

	def shipped(self):
		path = frappe.get_app_path("erpnext", "accounts", "doctype", "payment_gateway_account", "payment_gateway_account.json")
		with open(path) as f:
			return json.load(f)

	def test_the_doctype_is_identical_to_the_one_erpnext_ships(self):
		shipped, db = self.shipped(), frappe.get_doc("DocType", self.DT)
		self.assertEqual((db.module, db.custom, db.issingle, db.istable), ("Accounts", 0, 0, 0))
		skip = {"fields", "permissions", "actions", "links", "states", "creation", "modified", "owner", "modified_by", "doctype", "name", "field_order", "index_web_pages_for_search", "row_format", "make_attachments_public"}
		for key, value in shipped.items():
			if key in skip:
				continue
			have = db.get(key)
			self.assertTrue((have in (None, "", 0) and value in (None, "", 0)) or str(have) == str(value), f"{key}: shipped {value!r}, database {have!r}")
		db_fields = {f.fieldname: f for f in db.fields}
		self.assertEqual(set(db_fields), {f["fieldname"] for f in shipped["fields"]})  # none of ours
		for field in shipped["fields"]:
			for key, value in field.items():
				have = db_fields[field["fieldname"]].get(key)
				self.assertTrue((have in (None, "", 0) and value in (None, "", 0)) or str(have) == str(value), f"{field['fieldname']}.{key}: shipped {value!r}, database {have!r}")
		self.assertEqual([f.fieldname for f in db.fields], shipped["field_order"])

		def perms(rows):
			return sorted((p.get("role"), int(p.get("permlevel") or 0), tuple(k for k in ("read", "write", "create", "delete", "report", "export", "share", "print", "email") if int(p.get(k) or 0))) for p in rows)

		self.assertEqual(perms(db.permissions), perms(shipped["permissions"]))

	def test_nothing_of_ours_is_layered_on_it(self):
		self.assertEqual(frappe.db.count("Custom Field", {"dt": self.DT}), 0)
		self.assertEqual(frappe.db.count("Property Setter", {"doc_type": self.DT}), 0)
		self.assertEqual(frappe.db.count("Custom DocPerm", {"parent": self.DT}), 0)
		self.assertEqual(frappe.db.count("Client Script", {"dt": self.DT}), 0)
		self.assertEqual(frappe.db.count(self.DT), 0)  # our rows live in Estate Payment Gateway

	def test_its_table_has_only_the_columns_erpnext_defines_and_our_old_child_table_is_gone(self):
		from frappe.model.meta import trim_table

		self.assertEqual(trim_table(self.DT, dry_run=True), [])  # no column the DocType does not define
		self.assertFalse(frappe.db.table_exists("Payment Gateway Account Company"))
		self.assertFalse(frappe.db.exists("DocType", "Payment Gateway Account Company"))

	def test_the_cleanup_patch_is_safe_to_re_run(self):
		from estate_ops.patches import clean_payment_gateway_account_leftovers as patch_mod

		patch_mod.execute()
		patch_mod.execute()
		self.assertEqual(frappe.db.get_value("DocType", self.DT, "module"), "Accounts")


# --- the service user, and the real endpoint as Guest ------------------------------------------------------------
def call_endpoint(payload, token=TOKEN, ip="172.30.0.5"):
	"""POST to the real whitelisted endpoint function exactly as Frappe serves it to estavo-hooks (an anonymous caller, Guest)."""
	import hashlib
	import hmac
	import time

	from werkzeug.test import EnvironBuilder
	from werkzeug.wrappers import Request

	raw = json.dumps(payload).encode()
	ts = str(int(time.time()))
	sig = hmac.new(token.encode(), f"{ts}.test.".encode() + raw, hashlib.sha256).hexdigest()  # as estavo-hooks signs a test event
	frappe.set_user("Guest")
	try:
		builder = EnvironBuilder(method="POST", data=raw, headers={"X-Estavo-Timestamp": ts, "X-Estavo-Signature": sig, "X-Estavo-Environment": "test", "Content-Type": "application/json"},
			environ_base={"REMOTE_ADDR": ip})
		frappe.local.request = Request(builder.get_environ())
		frappe.local.request_ip = ip
		frappe.local.response = frappe._dict()
		out = hooks_client.event()
		return out, frappe.local.response.get("http_status_code"), frappe.session.user
	finally:
		frappe.set_user("Administrator")


class TestServiceUserAndRealEndpoint(Base):
	def signed(self, txn, amount=None, status="SUCCESS", ref=None, date="2026-11-12T10:18:12.027Z"):
		"""A Paystack charge.success as estavo-hooks forwards it, with the verify answer to match."""
		amount = txn.gross_amount if amount is None else amount
		data = {"id": ref or f"REF{frappe.generate_hash(length=14).upper()}", "status": "success" if status == "SUCCESS" else "failed", "reference": txn.our_ref,
			"amount": int(round(float(amount) * 100)), "currency": "NGN", "paid_at": date, "channel": "card",
			"authorization": {"sender_name": "FLEXSOURCE TEST", "sender_bank": "Test Bank"}}
		paystack.MOCK_VERIFY[txn.our_ref] = dict(data)
		return {"event": "charge.success" if status == "SUCCESS" else "charge.failed", "data": data}

	def test_a_signed_webhook_as_guest_posts_a_payment_entry_as_the_payment_gateway_user(self):
		inv = self.bill(0, amount=10000)
		txn = self.session("everything")
		payload = self.signed(txn)
		out, status, user_after = call_endpoint(payload)
		self.assertEqual((status, out["detail"]), (200, "queued"))
		self.assertEqual(user_after, "Guest")  # the caller's identity is put back
		txn.reload()
		self.assertEqual(txn.status, "SUCCESS")
		pe = frappe.get_doc("Payment Entry", txn.payment_entry)
		self.assertEqual(pe.docstatus, 1)
		self.assertEqual((pe.owner, pe.modified_by), (service_user.USER, service_user.USER))  # the audit trail says "Payment Gateway"
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 0)
		event = frappe.get_doc("Gateway Event", {"merchant_reference": txn.our_ref})
		self.assertEqual((event.owner, event.client_ip, event.processed), (service_user.USER, "estavo-hooks", 1))  # who delivered it is recorded on every event

	def test_the_payment_entry_carries_every_id(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		call_endpoint(self.signed(txn, ref="REFABC123"))
		pe = frappe.get_doc("Payment Entry", frappe.db.get_value("Gateway Transaction", txn.name, "payment_entry"))
		self.assertEqual(pe.reference_no, "REFABC123")  # ERPNext's own Reference No = Paystack's transaction id
		self.assertEqual(str(pe.reference_date), "2026-11-12")  # the payment date (Paystack's paid_at), not the day we posted
		self.assertEqual((pe.gateway_our_reference, pe.gateway_reference, pe.gateway_transaction), (txn.our_ref, "REFABC123", txn.name))
		self.assertEqual((pe.gateway_sender_name, pe.unit), ("FLEXSOURCE TEST", self.unit.name))
		gl = frappe.get_all("GL Entry", filters={"voucher_no": pe.name, "is_cancelled": 0}, fields=["account", "against_voucher"], limit=1)
		self.assertTrue(gl)

	def test_the_retry_job_posts_as_the_payment_gateway_user(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		payload = self.signed(txn)
		with patch("estate_ops.payments.processing.post_payment_entry", side_effect=RuntimeError("ledger locked")):
			call_endpoint(payload)
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "NEEDS_REVIEW")
		frappe.set_user("Administrator")
		jobs.retry_unposted()
		txn.reload()
		self.assertEqual(txn.status, "SUCCESS")
		self.assertEqual(frappe.db.get_value("Payment Entry", txn.payment_entry, "owner"), service_user.USER)

	def test_the_receipt_is_queued_when_a_payment_is_posted_by_a_guest_webhook(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		payload = self.signed(txn)
		with patch("estate_ops.whatsapp.notify._enqueue") as queued:
			call_endpoint(payload)
		queued.assert_called_once()

	def test_the_receipt_job_runs_fine_as_the_payment_gateway_user(self):
		"""frappe.enqueue runs the queued job as the user who queued it: here, "Payment Gateway"."""
		from estate_ops.whatsapp import notify

		self.bill(0, amount=10000)
		txn = self.session("everything")
		self.pay(txn)
		pe = frappe.db.get_value("Gateway Transaction", txn.name, "payment_entry")
		with service_user.as_gateway():
			notify.send_payment_receipt(pe)  # notifications are off: it is logged as suppressed, not sent
		self.assertTrue(frappe.db.exists("Estate Notification Log", {"reference_name": pe}))

	def test_the_service_user_cannot_be_logged_into_and_is_narrow(self):
		service_user.ensure()
		user = frappe.get_doc("User", service_user.USER)
		self.assertEqual((user.enabled, user.user_type), (0, "Website User"))  # login disabled; no desk access
		self.assertFalse(frappe.db.get_value("User", user.name, "api_key"))  # no API key
		self.assertFalse(frappe.db.sql("select 1 from __Auth where doctype = 'User' and name = %s and fieldname = 'password'", user.name))  # no password
		self.assertEqual({r.role for r in user.roles}, {service_user.ROLE})  # exactly one role, no "Accounts User"
		self.assertEqual(frappe.db.get_value("Role", service_user.ROLE, "desk_access"), 0)
		from frappe.utils.password import check_password

		with self.assertRaises(Exception):
			check_password(user.name, "anything")
		self.assertNotIn("System Manager", frappe.get_roles(service_user.USER))
		self.assertNotEqual(service_user.USER, "Administrator")

	def test_the_service_user_has_exactly_the_listed_rights_and_nothing_else(self):
		service_user.ensure()
		rows = frappe.get_all("Custom DocPerm", filters={"role": service_user.ROLE}, fields=["parent", "permlevel", "read", "write", "create", "submit", "cancel", "delete", "amend"])
		got = {r.parent: tuple(f for f in ("read", "write", "create", "submit", "cancel", "delete", "amend") if r.get(f)) for r in rows if r.permlevel == 0}
		for doctype, rights in service_user.RIGHTS.items():
			if frappe.db.exists("DocType", doctype):
				self.assertEqual(got.get(doctype), tuple(r for r in ("read", "write", "create", "submit") if r in rights), doctype)
		own = {r.parent for r in frappe.get_all("DocPerm", filters={"role": service_user.ROLE}, fields=["parent"])}
		self.assertTrue(own <= {"Gateway Transaction", "Gateway Event", "Gateway Status Change"}, own)
		self.assertEqual([r for r in frappe.get_roles(service_user.USER) if r not in ("All", "Guest", "Desk User", service_user.ROLE)], [])  # All/Guest/Desk User are automatic for every System User

	def test_the_service_user_cannot_do_more_than_post_a_payment(self):
		pe = frappe.new_doc("Payment Entry")
		with service_user.as_gateway():
			self.assertTrue(frappe.has_permission("Payment Entry", "submit"))
			for doctype, right in (("Payment Entry", "cancel"), ("Payment Entry", "delete"), ("Sales Invoice", "write"), ("Sales Invoice", "submit"),
					("Journal Entry", "create"), ("Customer", "write"), ("Account", "write"), ("User", "write"), ("User", "create"),
					("Role", "write"), ("GL Entry", "write"), ("Bank Account", "read"), ("Estate Payment Gateway", "read"), ("Estate Payment Gateway", "write"),
					("Estate Settings", "write"), ("Unit", "write"), ("Employee", "read"), ("Item", "read"), ("Stock Entry", "read")):
				if frappe.db.exists("DocType", doctype):
					# User: Frappe lets every user read/write only their OWN User record (automatic All role), so ask about someone else's
					doc = "Administrator" if doctype == "User" else None
					self.assertFalse(frappe.has_permission(doctype, right, doc=doc), (doctype, right))
			# Journal Entries are readable only one by one, where a transferred debt shares that entry with this user
			self.assertFalse(frappe.has_permission("Journal Entry", "read", doc=frappe.new_doc("Journal Entry")))

	def test_it_is_not_refused_on_a_staff_household_but_its_action_is_logged(self):
		from estate_ops.portal import self_dealing

		staff = self.user("Estate Administrator")
		with patch.object(self_dealing, "staff_contacts", return_value={"C-1": staff}), patch.object(self_dealing, "related_staff", return_value={staff}):
			with service_user.as_gateway():
				self_dealing.check("Payment Entry submit", [self.customer.name], "Payment Entry", "ACC-PAY-X")  # not refused
			frappe.set_user(staff)
			with self.assertRaises(frappe.PermissionError):
				self_dealing.check("Payment Entry submit", [self.customer.name], "Payment Entry", "ACC-PAY-Y")  # an ordinary related staff user still is
			frappe.set_user("Administrator")
		self.assertTrue(frappe.db.exists("Staff Action Log", {"acted_by": service_user.USER, "outcome": "Done by Payment Gateway", "customer": self.customer.name}))

	def test_as_gateway_always_puts_the_user_back(self):
		frappe.set_user("Guest")
		try:
			with self.assertRaises(RuntimeError):
				with service_user.as_gateway():
					self.assertEqual(frappe.session.user, service_user.USER)
					raise RuntimeError("boom")
			self.assertEqual(frappe.session.user, "Guest")
		finally:
			frappe.set_user("Administrator")


# --- transaction ids per subscriber ----------------------------------------------------------------------------
class TestTransactionIds(Base):
	def history(self, txn):
		return [r.status for r in frappe.get_doc("Gateway Transaction", txn.name).status_history]

	def test_every_attempt_is_linked_to_customer_and_unit_with_timestamped_history(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		self.assertEqual((txn.customer, txn.unit), (self.customer.name, self.unit.name))
		self.assertEqual(self.history(txn), ["PENDING"])
		self.pay(txn, amount=txn.gross_amount - 1000)  # wrong amount
		self.pay(txn)
		self.assertEqual(self.history(txn), ["PENDING", "MISMATCH", "SUCCESS"])
		row = frappe.get_doc("Gateway Transaction", txn.name).status_history[-1]
		self.assertTrue(row.changed_on and row.changed_by)

	def test_an_expired_attempt_is_kept_with_its_history(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		frappe.db.set_value("Gateway Transaction", txn.name, "expires_at", add_to_date(now_datetime(), minutes=-10))
		paystack.MOCK_VERIFY[txn.our_ref] = verified(txn, status="abandoned")  # Paystack: never paid
		jobs.expire_and_query()
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "EXPIRED")
		self.assertEqual(self.history(txn), ["PENDING", "EXPIRED"])

	def test_a_failed_attempt_is_kept_linked_with_history(self):
		self.bill(0, amount=10000)
		self.mode("Demo", [self.user("Estate Administrator")])
		user = frappe.get_doc("Estate Settings", self.company).demo_testers[0].user
		with patch("estate_ops.payments.paystack.PaystackAdapter.create_transfer_session", side_effect=GatewayError("Paystack down")):
			with self.assertRaises(frappe.ValidationError):
				sessions.start_session(self.customer.name, self.unit.name, "everything", user=user)
		failed = frappe.get_all("Gateway Transaction", filters={"status": "FAILED", "customer": self.customer.name}, fields=["name", "unit"])
		self.assertEqual(len(failed), 1)
		self.assertEqual(failed[0].unit, self.unit.name)
		self.assertEqual(self.history(frappe._dict(name=failed[0].name)), ["FAILED"])

	def test_a_transaction_without_customer_and_unit_is_refused(self):
		doc = frappe.get_doc(
			{"doctype": "Gateway Transaction", "our_ref": "TST-NOBODY-20261112000000-aaaaa", "status": "PENDING", "gateway_account": self.account.name, "environment": "sandbox",
			 "payment_mode": "Demo", "company": self.company, "purpose": "everything", "allocation": "[]", "net_amount": 1, "base_fee": 0, "fee_vat": 0, "gross_amount": 1,
			 "settings_snapshot": "{}", "dva_account_number": "0", "expires_at": now_datetime()}
		)
		with self.assertRaises(frappe.ValidationError):
			doc.insert(ignore_permissions=True)

	def test_reference_no_is_mandatory_for_bank_transfer_and_gateway_modes(self):
		from erpnext.accounts.party import get_party_account

		accts = accounting.ensure_for(self.company, self.account.name, "sandbox")

		def entry(reference_no):
			return frappe.get_doc(
				{
					"doctype": "Payment Entry", "payment_type": "Receive", "company": self.company, "posting_date": today(), "party_type": "Customer", "party": self.customer.name,
					"mode_of_payment": accounting.PAYSTACK_TEST, "paid_from": get_party_account("Customer", self.customer.name, self.company), "paid_to": accts["clearing"],
					"paid_amount": 500, "received_amount": 500, "reference_no": reference_no, "reference_date": today(),
				}
			)

		with self.assertRaises(frappe.ValidationError) as caught:
			entry("").insert(ignore_permissions=True)
		self.assertIn("Reference No is required for Paystack (Test)", str(caught.exception))
		entry("BANK-REF-1").insert(ignore_permissions=True)

	def test_the_subscriber_payment_log_lists_attempts_with_both_references(self):
		from estate_ops.estate_ops.report.subscriber_payment_log import subscriber_payment_log as report

		self.bill(0, amount=10000)
		paid = self.session("everything")
		self.pay(paid, ref="REFLOG1")
		paid.reload()
		self.assertEqual(paid.status, "SUCCESS")
		ahead = self.session("ahead", amount=23000)
		frappe.db.set_value("Gateway Transaction", ahead.name, "expires_at", add_to_date(now_datetime(), minutes=-10))
		paystack.MOCK_VERIFY[ahead.our_ref] = verified(ahead, status="abandoned")  # Paystack: never paid
		jobs.expire_and_query()
		columns, rows = report.execute({"customer": self.customer.name})
		self.assertEqual([c["fieldname"] for c in columns], ["date", "customer", "unit", "our_ref", "squad_transaction_ref", "net_amount", "fee", "vat", "gross_amount", "status", "sender_name", "payment_entry", "receipt"])
		by_status = {r.status: r for r in rows}
		self.assertEqual(set(by_status), {"SUCCESS", "EXPIRED"})  # the expired attempt is listed too
		self.assertEqual((by_status["SUCCESS"].our_ref, by_status["SUCCESS"].squad_transaction_ref, by_status["SUCCESS"].sender_name), (paid.our_ref, "REFLOG1", "A PAYER"))
		self.assertTrue(by_status["SUCCESS"].payment_entry and by_status["SUCCESS"].receipt.endswith("/my-estate/receipt/" + by_status["SUCCESS"].payment_entry))
		self.assertEqual(len(report.execute({"unit": self.unit.name, "status": "EXPIRED"})[1]), 1)
		self.assertEqual(len(report.execute({"customer": "no-such-customer"})[1]), 0)
		other = self.user("Customer")
		frappe.set_user(other)
		try:
			with self.assertRaises(frappe.PermissionError):
				report.execute({})
		finally:
			frappe.set_user("Administrator")
		self.assertEqual({r.role for r in frappe.get_doc("Report", "Subscriber Payment Log").roles}, {"Finance Office", "Estate Administrator", "Estate President", "System Manager"})

	def test_customer_and_unit_have_a_payments_section(self):
		hooks = frappe.get_hooks("override_doctype_dashboards")
		self.assertIn("estate_ops.payments.dashboard.customer", hooks["Customer"])
		self.assertIn("estate_ops.payments.dashboard.unit", hooks["Unit"])
		from estate_ops.payments import dashboard

		for data in (dashboard.customer({"fieldname": "customer", "transactions": []}), dashboard.unit({})):
			items = [i for t in data["transactions"] for i in t["items"]]
			self.assertIn("Gateway Transaction", items)
			self.assertIn("Payment Entry", items)

	def test_receipt_statement_and_messages_show_both_references(self):
		from estate_ops.portal import documents
		from estate_ops.whatsapp import notify

		self.bill(0, amount=10000)
		txn = self.session("everything")
		self.pay(txn, ref="REFRCPT9")
		pe = frappe.db.get_value("Gateway Transaction", txn.name, "payment_entry")
		html = documents.receipt_html(documents.receipt_data(pe))
		self.assertIn(txn.our_ref, html)
		self.assertIn("REFRCPT9", html)
		statement = documents.statement_html(documents.statement_data(self.customer.name, add_days(today(), -1), add_days(today(), 1)))
		self.assertIn(txn.our_ref, statement)
		self.assertIn("REFRCPT9", statement)
		with patch.object(notify, "customer_recipient", return_value=("CONTACT", self.company)), patch.object(notify, "send") as send:
			notify.send_payment_receipt(pe)
		params = send.call_args.args[3]
		self.assertIn(txn.our_ref, params[2])
		self.assertIn("REFRCPT9", params[2])
		self.assertIn(txn.our_ref, send.call_args.kwargs["email_body"])
		refs = documents.payment_references(frappe.get_doc("Payment Entry", pe))
		self.assertEqual((refs["ours"], refs["gateway"]), (txn.our_ref, "REFRCPT9"))

	def test_a_payment_recorded_by_hand_shows_its_reference_no(self):
		from estate_ops.portal import documents

		pe = self.add_credit(5000)
		refs = documents.payment_references(pe)
		self.assertEqual((refs["ours"], refs["gateway"], refs["reference"]), (None, None, "T"))
		self.assertEqual(documents.reference_text(refs), "T")

	def test_the_transfer_window_minimum_is_15(self):
		for bad in (4, 14):
			with self.assertRaises(frappe.ValidationError):
				self.settings(transfer_session_minutes=bad)
		self.settings(transfer_session_minutes=15)
		self.assertEqual(gateway.clamp(1, 15, 1440), 15)
