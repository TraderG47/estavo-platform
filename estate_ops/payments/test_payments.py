"""Phase 5: Squad payments by bank transfer. Mock mode only: no test ever calls Squad."""

import json
import threading
from decimal import Decimal
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_to_date, add_months, get_first_day, now_datetime, today

from estate_ops.estate_ops.doctype.gateway_event.gateway_event import GatewayEvent
from estate_ops.billing import credit as credit_mod
from estate_ops.billing import suspension
from estate_ops.billing.setup import setup_billing
from estate_ops.utils.role_users import as_user
from estate_ops.payments import accounting, fees, gateway, jobs, processing, sessions
from estate_ops.payments import pool as pool_mod
from estate_ops.payments import portal as pay_portal
from estate_ops.payments import service_user, squad
from estate_ops.payments.providers import GatewayError
from estate_ops.utils import account_status as status_mod
from estate_ops.utils.estate_test_fixtures import add_occupant, make_company, make_contact, make_customer, make_invoice, make_unit, unique_phone

COMMIT = patch.object(frappe.db, "commit")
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
		self.key = "sandbox_sk_" + frappe.generate_hash(length=24)
		self.account = self.make_account()
		self.settings(active_gateway_account=self.account.name, payments_fallback_email="payments@kingsbayestate.example", notifications_enabled=0, billing_enabled=1)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	# -- builders -------------------------------------------------------------------
	def make_account(self, environment="sandbox", mock=1, key=None):
		if key is None:
			key = self.key if environment == "sandbox" else "sk_" + frappe.generate_hash(length=24)
		return frappe.get_doc(
			{
				"doctype": "Estate Payment Gateway", "account_name": f"Test Squad {(tag := frappe.generate_hash(length=6))}", "gateway_id": f"test-squad-{tag}", "provider": "Squad",
				"environment": environment, "mock_mode": mock, "secret_key": key, "enabled": 1, "companies": [{"company": self.company}],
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

	def session(self, purpose="everything", amount=None, mode="Demo", user=None):
		user = user or self.user("Estate Administrator")
		self.last_user = user
		self.mode(mode, [user] if mode == "Demo" else [])
		frappe.set_user("Administrator")
		return sessions.start_session(self.customer.name, self.unit.name, purpose, amount, user=user)

	def pay(self, txn, amount=None, status="SUCCESS", ref=None, key=None, sign=True):
		"""Fire a correctly signed webhook (or a badly signed one) for a session."""
		payload = {
			"transaction_reference": ref or f"SQD{frappe.generate_hash(length=10)}", "merchant_reference": txn.our_ref,
			"amount_received": f"{(amount if amount is not None else txn.gross_amount):.2f}", "transaction_status": status, "sender_name": "A PAYER",
		}
		signature = squad.signature_for(payload, key or self.key) if sign else "0" * 128
		frappe.set_user("Guest")  # a real webhook has no user: the processing chain must work as Guest
		try:
			return processing.handle_webhook(json.dumps(payload).encode(), signature), payload
		finally:
			frappe.set_user("Administrator")


# --- configurable missed-payment checks (Estate Settings) and the sandbox outage switch --------------------------------

	def logged(self, txn, ref="REFLOG0001", amount=None, payload=None, verify=True):
		"""Put the payment in Squad's webhook error log (and, like Squad's verify call, show SUCCESS for the KBE reference)."""
		body = {"merchant_reference": txn.our_ref, "principal_amount": f"{Decimal(str(txn.gross_amount if amount is None else amount)):.2f}", "sender_name": "LATE",
			"transaction_date": "2026-11-29T10:00:00.000Z", "transaction_reference": ref, **(payload or {})}
		squad.MOCK_WEBHOOK_LOGS.append({"transaction_ref": ref, "id": "id-" + ref, "payload": body})
		self.addCleanup(squad.MOCK_WEBHOOK_LOGS.clear)
		self.addCleanup(squad.MOCK_DELETED_LOGS.clear)
		if verify:
			squad.MOCK_QUERY_RESULTS[txn.our_ref] = [{"status": "SUCCESS"}]
			self.addCleanup(squad.MOCK_QUERY_RESULTS.clear)
		return ref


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
		squad.MOCK_WEBHOOK_LOGS.append({"transaction_ref": "REFOFF1", "payload": {"merchant_reference": txn.our_ref, "principal_amount": f"{txn.gross_amount:.2f}"}})
		squad.MOCK_QUERY_RESULTS[txn.our_ref] = [{"status": "SUCCESS"}]
		self.addCleanup(squad.MOCK_WEBHOOK_LOGS.clear)
		self.addCleanup(squad.MOCK_QUERY_RESULTS.clear)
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
		self.assertEqual(squad.MOCK_DELETED_LOGS, [])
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


class TestOutageSwitch(Base):
	def test_switching_on_sets_a_30_minute_limit_and_logs_it(self):
		acct = self.account
		acct.simulate_webhook_outage = 1
		acct.save(ignore_permissions=True)
		acct.reload()
		minutes = (acct.outage_until - now_datetime()).total_seconds() / 60
		self.assertTrue(29 <= minutes <= 30.1, minutes)
		self.assertTrue(frappe.db.exists("Gateway Change Log", {"what": "Webhook outage simulation switched ON", "gateway_account": acct.name}))
		acct.simulate_webhook_outage = 0
		acct.save(ignore_permissions=True)
		self.assertTrue(frappe.db.exists("Gateway Change Log", {"what": "Webhook outage simulation switched OFF", "gateway_account": acct.name}))
		self.assertIsNone(frappe.db.get_value("Estate Payment Gateway", acct.name, "outage_until"))

	def test_it_is_refused_on_a_live_account(self):
		live = self.make_account("live")
		live.simulate_webhook_outage = 1
		with self.assertRaises(frappe.ValidationError):
			live.save(ignore_permissions=True)

	def test_only_a_system_manager_can_switch_it(self):
		frappe.set_user(self.user("Finance Office"))
		self.addCleanup(frappe.set_user, "Administrator")
		acct = frappe.get_doc("Estate Payment Gateway", self.account.name)
		acct.simulate_webhook_outage = 1
		with self.assertRaises((frappe.PermissionError, frappe.ValidationError)):
			acct.save()
		self.assertEqual(frappe.db.get_value("Estate Payment Gateway", self.account.name, "simulate_webhook_outage"), 0)

	def test_while_on_the_webhook_answers_503_and_processes_nothing_and_when_off_it_posts(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		self.account.simulate_webhook_outage = 1
		self.account.save(ignore_permissions=True)
		events = frappe.db.count("Gateway Event")
		(status, _detail), _payload = self.pay(txn, ref="REFOUT1")
		self.assertEqual(status, 503)
		self.assertEqual(frappe.db.count("Gateway Event"), events)  # not even recorded
		self.assertIsNone(frappe.db.get_value("Gateway Transaction", txn.name, "payment_entry"))
		self.account.reload()
		self.account.simulate_webhook_outage = 0
		self.account.save(ignore_permissions=True)
		(status, _detail), _payload = self.pay(txn, ref="REFOUT1")
		self.assertEqual(status, 200)
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "SUCCESS")

	def test_it_switches_itself_off_after_30_minutes(self):
		from estate_ops.estate_ops.doctype.estate_payment_gateway.estate_payment_gateway import expire_outage_switches, outage_active

		self.account.simulate_webhook_outage = 1
		self.account.save(ignore_permissions=True)
		self.assertTrue(outage_active(self.account.name))
		frappe.db.set_value("Estate Payment Gateway", self.account.name, "outage_until", add_to_date(now_datetime(), minutes=-1))
		self.assertFalse(outage_active(self.account.name))  # off at once, whatever the checkbox says
		expire_outage_switches()
		self.assertEqual(frappe.db.get_value("Estate Payment Gateway", self.account.name, "simulate_webhook_outage"), 0)
		self.assertTrue(frappe.db.exists("Gateway Change Log", {"what": ["like", "Webhook outage simulation switched OFF (30-minute limit)%"], "gateway_account": self.account.name}))


# --- the surcharge maths (v1's wsp_compute_fee, in kobo) ------------------------------------------
class TestFees(IntegrationTestCase):
	def test_uncapped_fee_is_grossed_up_so_the_estate_receives_exactly_the_net(self):
		for net in (1_000_00, 10_000_00, 20_500_00, 50_000_00):
			out = fees.compute(net)
			base_on_gross = out["gross"] * 0.01
			squads_take = base_on_gross * 1.075
			self.assertAlmostEqual(out["gross"] - squads_take, net, delta=1.5)  # received == net, to the kobo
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
	def test_sandbox_key_only_on_a_sandbox_account(self):
		with self.assertRaises(frappe.ValidationError):
			self.make_account(environment="live", key="sandbox_sk_" + "a" * 20)
		with self.assertRaises(frappe.ValidationError):
			self.make_account(environment="sandbox", key="sk_" + "a" * 20)  # a live key on a sandbox account

	def test_changing_the_environment_re_checks_the_stored_key(self):
		self.account.environment = "live"
		with self.assertRaises(frappe.ValidationError):
			self.account.save(ignore_permissions=True)

	def test_key_is_encrypted_never_shown_and_its_change_is_logged_without_it(self):
		self.assertNotIn(self.key, json.dumps(self.account.as_dict(), default=str))
		self.assertEqual(self.account.get_password("secret_key"), self.key)
		self.assertTrue(self.account.key_status.startswith("Set, last changed"))
		new_key = "sandbox_sk_" + frappe.generate_hash(length=24)
		doc = frappe.get_doc("Estate Payment Gateway", self.account.name)
		doc.secret_key = new_key
		doc.save(ignore_permissions=True)
		self.assertEqual(doc.get_password("secret_key"), new_key)
		logs = frappe.get_all("Gateway Change Log", filters={"gateway_account": self.account.name}, fields=["what", "old_value", "new_value", "changed_by"])
		self.assertIn("Secret key changed", [l.what for l in logs])
		blob = json.dumps(logs)
		self.assertNotIn(new_key, blob)
		self.assertNotIn(self.key, blob)
		self.assertNotIn(new_key, json.dumps(frappe.get_all("Version", filters={"ref_doctype": "Estate Payment Gateway", "docname": self.account.name}, fields=["data"])))

	def test_reopening_the_form_without_a_new_key_does_not_log_a_key_change(self):
		before = frappe.db.count("Gateway Change Log", {"what": "Secret key changed"})
		doc = frappe.get_doc("Estate Payment Gateway", self.account.name)
		doc.merchant_note = "Flexsource's Squad sandbox account"
		doc.save(ignore_permissions=True)
		self.assertEqual(frappe.db.count("Gateway Change Log", {"what": "Secret key changed"}), before)
		self.assertEqual(doc.get_password("secret_key"), self.key)

	def test_the_id_is_a_slug_set_once_and_the_label_is_separate(self):
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc({"doctype": "Estate Payment Gateway", "gateway_id": "Bad Id!", "account_name": "Whatever", "environment": "sandbox", "mock_mode": 1}).insert(ignore_permissions=True)
		self.assertEqual(self.account.name, self.account.gateway_id)
		self.assertTrue(self.account.account_name.startswith("Test Squad"))
		meta = frappe.get_meta("Estate Payment Gateway")
		self.assertEqual(meta.get_field("gateway_id").set_only_once, 1)
		clearing = frappe.db.get_value("Estate Payment Gateway Company", {"parent": self.account.name, "company": self.company}, "clearing_account")
		self.assertTrue(clearing.startswith("Squad Clearing (Sandbox)"))  # named for the environment, not the merchant or the label
		self.assertNotIn("Flexsource", clearing)

	def test_our_doctype_no_longer_clashes_with_erpnexts_payment_gateway_account(self):
		self.assertEqual(frappe.db.get_value("DocType", "Estate Payment Gateway", "module"), "Estate Ops")
		self.assertEqual(frappe.db.get_value("DocType", "Payment Gateway Account", "module"), "Accounts")  # ERPNext's own, restored
		self.assertTrue(frappe.get_meta("Payment Gateway Account").has_field("payment_gateway"))
		self.assertFalse(frappe.get_meta("Payment Gateway Account").has_field("mock_mode"))
		self.assertFalse(frappe.db.exists("DocType", "Payment Gateway Account Company"))

	def test_the_rename_migration_moves_a_row_its_key_and_its_links(self):
		from estate_ops.patches import estate_payment_gateway as patch_mod

		self.assertEqual(patch_mod.slug("Flexsource - Squad sandbox"), "flexsource-sandbox")
		self.assertEqual(patch_mod.slug("Kingsbay - Squad live"), "kingsbay-squad-live")
		old = {"name": "Old Label", "account_name": "Old Label", "provider": "Squad", "merchant_owner": "Flexsource Ltd", "environment": "sandbox", "enabled": 1,
			"mock_mode": 1, "settlement_account": None, "key_changed_on": None, "key_changed_by": None, "key_status": "Set"}
		marker = frappe.get_doc({"doctype": "Gateway Change Log", "what": "marker", "gateway_account": self.account.name}).insert(ignore_permissions=True)
		frappe.db.set_value("Gateway Change Log", marker.name, "gateway_account", "Old Label")  # a row still pointing at the old ID
		real_sql, real_exists, real_delete = frappe.db.sql, frappe.db.table_exists, frappe.db.delete
		removed = []
		with patch.object(patch_mod, "get_decrypted_password", return_value=self.key), patch.object(patch_mod, "delete_all_passwords_for") as wiped, \
			patch.object(patch_mod, "slug", return_value="moved-account"), \
			patch.object(frappe.db, "sql", side_effect=lambda q, *a, **k: [(self.company,)] if "Payment Gateway Account Company" in q else real_sql(q, *a, **k)), \
			patch.object(frappe.db, "table_exists", side_effect=lambda t: True if t == "Payment Gateway Account Company" else real_exists(t)), \
			patch.object(frappe.db, "delete", side_effect=lambda dt, *a, **k: removed.append(dt) if dt in ("Payment Gateway Account", "Payment Gateway Account Company") else real_delete(dt, *a, **k)):
			patch_mod.copy_one(old)
		self.assertEqual(frappe.db.get_value("Gateway Change Log", marker.name, "gateway_account"), "moved-account")  # links re-pointed
		self.assertEqual(removed, ["Payment Gateway Account Company", "Payment Gateway Account"])  # old rows removed
		moved = frappe.get_doc("Estate Payment Gateway", "moved-account")
		self.assertEqual((moved.account_name, moved.environment, moved.mock_mode, moved.merchant_note), ("Old Label", "sandbox", 1, "Flexsource Ltd"))
		self.assertEqual(moved.get_password("secret_key"), self.key)  # the key travelled, encrypted
		self.assertEqual([r.company for r in moved.companies], [self.company])
		wiped.assert_called_once_with("Payment Gateway Account", "Old Label")
		self.assertFalse(frappe.db.exists("Gateway Change Log", {"what": "Secret key set", "gateway_account": "moved-account"}))  # a move logs nothing

	def test_every_record_shows_the_one_permanent_webhook_url(self):
		url = f"{frappe.utils.get_url()}/api/method/estate_ops.payments.squad.webhook"
		live = self.make_account(environment="live")
		for account in (self.account, live):
			self.assertEqual(account.webhook_url, url)  # the same for sandbox and live
			self.assertNotIn("account", account.webhook_url.split("webhook", 1)[1])  # no ?account=, no merchant or account name
			self.assertNotIn("?", account.webhook_url)
		self.assertIn("never by the URL", frappe.get_meta("Estate Payment Gateway").get_field("webhook_url").description)

	def test_merchant_note_and_bank_account_fields(self):
		meta = frappe.get_meta("Estate Payment Gateway")
		self.assertEqual(meta.get_field("merchant_note").fieldtype, "Small Text")
		self.assertIn("desk", meta.get_field("merchant_note").label.lower())
		self.assertFalse(meta.has_field("merchant_owner"))
		bank = meta.get_field("settlement_account")
		self.assertEqual(bank.label, "Estate bank account in ERPNext (for reconciliation)")
		self.assertEqual(bank.description, "The bank account in the estate's books that Squad pays out into. Used only to match Squad payouts in Bank Reconciliation. Where Squad actually pays out is set on Squad's website.")
		self.assertFalse(bank.reqd)
		self.assertFalse(self.account.settlement_account)  # blank on a new gateway

	def test_clearing_ledger_names_by_environment_with_a_fallback_for_a_second_account(self):
		company = "Phase5 Naming Test Co"
		make_company(company)
		sandbox = frappe.get_doc({"doctype": "Estate Payment Gateway", "gateway_id": "squad-sandbox-x", "account_name": "Squad - Sandbox", "environment": "sandbox", "mock_mode": 1,
			"secret_key": "sandbox_sk_" + frappe.generate_hash(length=20), "companies": [{"company": company}]}).insert(ignore_permissions=True)
		live = frappe.get_doc({"doctype": "Estate Payment Gateway", "gateway_id": "squad-live-x", "account_name": "Squad - Live", "environment": "live", "mock_mode": 1,
			"secret_key": "sk_" + frappe.generate_hash(length=20), "companies": [{"company": company}]}).insert(ignore_permissions=True)
		abbr = frappe.db.get_value("Company", company, "abbr")
		self.assertEqual([r.clearing_account for r in sandbox.companies], [f"Squad Clearing (Sandbox) - {abbr}"])
		self.assertEqual([r.clearing_account for r in live.companies], [f"Squad Clearing - {abbr}"])
		second = frappe.get_doc({"doctype": "Estate Payment Gateway", "gateway_id": "squad-sandbox-y", "account_name": "Second sandbox", "environment": "sandbox", "mock_mode": 1,
			"secret_key": "sandbox_sk_" + frappe.generate_hash(length=20), "companies": [{"company": company}]}).insert(ignore_permissions=True)
		self.assertEqual([r.clearing_account for r in second.companies], [f"Squad Clearing (Sandbox) (Second sandbox) - {abbr}"])  # never shares a ledger
		self.assertEqual(sandbox.save(ignore_permissions=True).companies[0].clearing_account, f"Squad Clearing (Sandbox) - {abbr}")  # and a re-save keeps its own

	def test_the_naming_patch_renames_the_gateway_the_ledger_and_moves_the_merchant_to_a_note(self):
		from estate_ops.patches import squad_sandbox_names as patch_mod

		company = "Phase5 Rename Test Co"
		make_company(company)
		abbr = frappe.db.get_value("Company", company, "abbr")
		if frappe.db.exists("Estate Payment Gateway", "flexsource-sandbox") or frappe.db.exists("Estate Payment Gateway", "squad-sandbox"):
			self.skipTest("a gateway with the production IDs already exists on this site")
		key = "sandbox_sk_" + frappe.generate_hash(length=20)
		doc = frappe.get_doc({"doctype": "Estate Payment Gateway", "gateway_id": "flexsource-sandbox", "account_name": "Flexsource - Squad sandbox", "environment": "sandbox",
			"mock_mode": 1, "secret_key": key, "companies": [{"company": company}]}).insert(ignore_permissions=True)
		from erpnext.accounts.doctype.account.account import update_account_number

		update_account_number(doc.companies[0].clearing_account, "Squad Clearing (Flexsource - Squad sandbox)")  # the state production was in
		frappe.db.set_value("Estate Payment Gateway", "flexsource-sandbox", "webhook_url", "https://x/y?account=flexsource-sandbox")
		frappe.db.set_value("Estate Settings", self.company, "active_gateway_account", "flexsource-sandbox")  # not a save: nothing re-saves the gateway before the patch
		patch_mod.execute()
		self.assertFalse(frappe.db.exists("Estate Payment Gateway", "flexsource-sandbox"))
		moved = frappe.get_doc("Estate Payment Gateway", "squad-sandbox")
		self.assertEqual((moved.gateway_id, moved.account_name, moved.merchant_note), ("squad-sandbox", "Squad - Sandbox", "Flexsource's Squad sandbox account"))
		self.assertEqual(moved.get_password("secret_key"), key)  # the key followed the rename
		self.assertEqual(moved.webhook_url, f"{frappe.utils.get_url()}/api/method/estate_ops.payments.squad.webhook")
		self.assertEqual(moved.companies[0].clearing_account, f"Squad Clearing (Sandbox) - {abbr}")
		self.assertFalse(frappe.db.exists("Account", f"Squad Clearing (Flexsource - Squad sandbox) - {abbr}"))
		self.assertEqual(frappe.db.get_value("Estate Settings", self.company, "active_gateway_account"), "squad-sandbox")  # links followed
		patch_mod.execute()  # safe to re-run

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
		self.account.secret_key = "sk_" + "b" * 20
		with self.assertRaises(frappe.ValidationError):
			self.account.save(ignore_permissions=True)

	def test_mode_and_account_changes_are_logged(self):
		self.mode("Demo")
		whats = [l.what for l in frappe.get_all("Gateway Change Log", filters={"company": self.company}, fields=["what"])]
		self.assertIn("Payment mode changed", whats)

	def test_settings_ranges(self):
		for bad in ({"advance_months_cap": 13}, {"advance_months_cap": 0}, {"transfer_session_minutes": 14}, {"transfer_session_minutes": 1441}, {"gateway_surcharge_percent": 100}):
			with self.assertRaises(frappe.ValidationError):
				self.settings(**bad)

	def test_clearing_account_fee_accounts_and_modes_are_created(self):
		clearing = frappe.db.get_value("Estate Payment Gateway Company", {"parent": self.account.name, "company": self.company}, "clearing_account")
		self.assertEqual(frappe.db.get_value("Account", clearing, "account_type"), "Bank")
		for name in (accounting.CHARGES, accounting.RECOVERED, accounting.VAT):
			self.assertTrue(frappe.db.exists("Account", {"company": self.company, "account_name": name}))
		self.assertEqual(frappe.db.get_value("Account", {"company": self.company, "account_name": accounting.VAT}, "root_type"), "Liability")
		self.assertTrue(frappe.db.exists("Mode of Payment", "Squad (Sandbox)"))
		self.assertTrue(frappe.db.exists("Mode of Payment Account", {"parent": "Squad (Sandbox)", "company": self.company}))  # one default per Company; each payment names its own clearing account

	def test_load_secret_command_reads_a_file_and_never_prints_it(self):
		import os
		import tempfile

		import click

		from estate_ops.commands import load_secret_into

		new_key = "sandbox_sk_" + frappe.generate_hash(length=24)
		with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as f:
			f.write(f"SQUAD_SECRET_KEY={new_key}\n")
		try:
			os.chmod(f.name, 0o600)
			message = load_secret_into(self.account.name, f.name)
			self.assertNotIn(new_key, message)
			self.assertEqual(frappe.get_doc("Estate Payment Gateway", self.account.name).get_password("secret_key"), new_key)
			os.chmod(f.name, 0o644)
			with self.assertRaises(click.ClickException) as refused:  # a file others can read is refused
				load_secret_into(self.account.name, f.name)
			self.assertNotIn(new_key, refused.exception.format_message())
			os.chmod(f.name, 0o600)
			live = self.make_account(environment="live")
			with self.assertRaises(frappe.ValidationError) as wrong:  # a sandbox key on a live account
				load_secret_into(live.name, f.name)
			self.assertNotIn(new_key, str(wrong.exception))
		finally:
			os.unlink(f.name)


# --- who is offered the Pay button -----------------------------------------------------------------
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
		self.assertEqual(txn.gross_amount, 10108.67)
		self.assertEqual(json.loads(txn.settings_snapshot)["percent"], 1)
		self.assertTrue(processing._consistent(txn))

	def test_session_record_and_mock_transfer_account(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		self.assertEqual((txn.status, txn.environment, txn.payment_mode, txn.customer, txn.unit), ("PENDING", "sandbox", "Demo", self.customer.name, self.unit.name))
		self.assertTrue(txn.our_ref.startswith("KBE-"))
		self.assertTrue(txn.dva_account_number.startswith("9000"))
		self.assertIn("MOCK", txn.dva_account_name)
		self.assertGreater(txn.expires_at, now_datetime())
		self.assertEqual((txn.net_amount, txn.base_fee, txn.fee_vat, txn.gross_amount), (10000, 101.09, 7.58, 10108.67))

	def test_transfer_window_is_configurable(self):
		self.bill(0)
		self.settings(transfer_session_minutes=15)  # Squad's minimum
		txn = self.session("everything")
		self.assertLess((txn.expires_at - now_datetime()).total_seconds(), 16 * 60)
		self.assertGreater((txn.expires_at - now_datetime()).total_seconds(), 14 * 60)

	def test_double_click_reuses_the_live_session(self):
		self.bill(0)
		first = self.session("everything")
		with patch("estate_ops.payments.squad.SquadAdapter.create_transfer_session") as issue:
			again = sessions.start_session(self.customer.name, self.unit.name, "everything", user=self.last_user)
		self.assertEqual(again.name, first.name)
		issue.assert_not_called()  # no second transfer account burned

	def test_placeholder_emails_never_go_to_squad(self):
		self.bill(0)
		contact = frappe.get_doc("Contact", self.contact.name)
		contact.append("email_ids", {"email_id": "x1@residents.invalid", "is_primary": 1})
		contact.append("links", {"link_doctype": "Customer", "link_name": self.customer.name})
		contact.save(ignore_permissions=True)
		self.assertEqual(sessions.payer_email(self.customer.name, self.company), "payments@kingsbayestate.example")  # the placeholder is skipped
		contact.append("email_ids", {"email_id": "real.payer@example.com", "is_primary": 0})
		contact.save(ignore_permissions=True)
		self.assertEqual(sessions.payer_email(self.customer.name, self.company), "real.payer@example.com")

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
	def test_valid_signature_posts_and_an_invalid_one_is_refused(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		squad_errors = frappe.db.count("Error Log", {"method": ["like", "%Squad%"]})
		(code, detail), payload = self.pay(txn, sign=False)
		self.assertEqual((code, detail), (401, "bad signature"))
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "PENDING")
		rejected = frappe.get_all("Gateway Event", filters={"merchant_reference": txn.our_ref}, fields=["event_status", "verified"])
		self.assertEqual([(r.event_status, r.verified) for r in rejected], [("REJECTED_SIGNATURE", 0)])  # recorded as a rejection, never as a payment event
		self.assertEqual(frappe.db.count("Error Log", {"method": ["like", "%Squad%"]}), squad_errors)  # and not an application error
		(code, _), _ = self.pay(txn, key="sandbox_sk_" + "z" * 24)  # signed with the wrong key
		self.assertEqual(code, 401)
		(code, detail), _ = self.pay(txn)
		self.assertEqual((code, detail), (200, "applied"))
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "SUCCESS")

	def test_signature_is_over_three_fields_not_the_raw_body(self):
		payload = {"transaction_reference": "T1", "amount_received": "100.00", "merchant_reference": "R1", "transaction_status": "SUCCESS", "extra": "x/y"}
		sig = squad.signature_for(payload, "k")
		self.assertEqual(sig, squad.signature_for({**payload, "extra": "different", "transaction_status": "MISMATCH"}, "k"))
		self.assertNotEqual(sig, squad.signature_for({**payload, "amount_received": "100.01"}, "k"))
		import hashlib
		import hmac

		self.assertEqual(sig, hmac.new(b"k", b'{"transaction_reference":"T1","amount_received":"100.00","merchant_reference":"R1"}', hashlib.sha512).hexdigest())
		adapter = squad.SquadAdapter(self.account)
		self.assertTrue(adapter.verify_webhook({"transaction_reference": "T1", "amount_received": "100.00", "merchant_reference": "R1"}, squad.signature_for(payload, self.key).upper()))  # case-insensitive

	def test_endpoint_is_guest_post_only(self):
		self.assertIn(squad.webhook, frappe.guest_methods)
		self.assertEqual(list(frappe.allowed_http_methods_for_whitelisted_func[squad.webhook]), ["POST"])

	def test_the_real_endpoint_needs_no_account_in_the_url(self):
		"""One permanent URL: the account comes from the payment's own session. A stray ?account= is accepted and ignored."""
		from types import SimpleNamespace

		self.bill(0, amount=10000)
		txn = self.session("everything")
		payload = {"transaction_reference": "SQDHTTP", "merchant_reference": txn.our_ref, "amount_received": f"{txn.gross_amount:.2f}", "transaction_status": "SUCCESS"}
		raw = json.dumps(payload).encode()
		sig = squad.signature_for(payload, self.key)

		def call(query_args, signature, body=raw):
			frappe.local.request = SimpleNamespace(args=query_args, get_data=lambda: body, headers={squad.SIGNATURE_HEADER: signature}, method="POST")
			frappe.local.form_dict = frappe._dict(json.loads(body))  # what Frappe builds for a JSON body
			frappe.local.response = frappe._dict()
			try:
				with patch("frappe.get_request_header", side_effect=lambda k, default=None: frappe.local.request.headers.get(k, default)):
					out = squad.webhook(**{k: v for k, v in frappe.local.form_dict.items() if k == "account"})
			finally:
				frappe.local.request = None
			return frappe.local.response.get("http_status_code"), out

		self.assertEqual(call({}, "0" * 128)[0], 401)  # bad signature, no account anywhere
		stranger = {"transaction_reference": "T", "merchant_reference": "KBE-NOT-OURS", "amount_received": "1.00", "transaction_status": "SUCCESS"}
		self.assertEqual(call({}, "0" * 128, json.dumps(stranger).encode())[0], 401)  # unknown reference and not vouched for
		status, out = call({"account": "a-wrong-account-name"}, sig)  # a bogus hint changes nothing
		self.assertEqual((status, out["detail"]), (200, "applied"))
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "SUCCESS")

	def test_a_stray_account_hint_is_never_trusted_or_shown(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		other = self.make_account(key="sandbox_sk_" + frappe.generate_hash(length=24))
		payload = {"transaction_reference": "T", "merchant_reference": txn.our_ref, "amount_received": f"{txn.gross_amount:.2f}", "transaction_status": "SUCCESS"}
		body = json.dumps(payload).encode()
		# signed by the OTHER account, with the hint pointing at it: still refused, because that account did not issue this session
		self.assertEqual(processing.handle_webhook(body, squad.signature_for(payload, "sandbox_sk_" + "q" * 24), hint=other.name)[0], 401)
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "PENDING")
		self.assertEqual(processing.handle_webhook(body, squad.signature_for(payload, self.key), hint=other.name), (200, "applied"))  # the issuer's key wins whatever the hint says

	def test_oversized_and_malformed_bodies_are_refused(self):
		self.assertEqual(processing.handle_webhook(b"x" * (10 * 1024 + 1), "s")[0], 413)
		self.assertEqual(processing.handle_webhook(b"not json", "s")[0], 400)
		self.assertEqual(processing.handle_webhook(b"[1,2]", "s")[0], 400)
		self.assertEqual(processing.handle_webhook(b"{}", "s")[0], 401)  # nothing identifies it and nothing vouches for it

	def test_the_raw_event_is_stored_as_received(self):
		self.bill(0)
		txn = self.session("everything")
		_, payload = self.pay(txn)
		event = frappe.get_doc("Gateway Event", {"merchant_reference": txn.our_ref})
		self.assertEqual(json.loads(event.raw_payload), payload)
		self.assertEqual((event.event_status, event.processed, event.gateway_account), ("SUCCESS", 1, self.account.name))

	def test_a_verified_webhook_for_an_unknown_reference_is_acknowledged(self):
		payload = {"transaction_reference": "T", "merchant_reference": "KBE-NOPE", "amount_received": "1.00", "transaction_status": "SUCCESS"}
		code, detail = processing.handle_webhook(json.dumps(payload).encode(), squad.signature_for(payload, self.key))
		self.assertEqual((code, detail), (200, "unknown reference"))
		event = frappe.get_doc("Gateway Event", {"merchant_reference": "KBE-NOPE"})
		self.assertEqual((event.verified, event.gateway_account, event.process_result), (1, self.account.name, "unknown reference"))  # vouched for by the active account, stored raw

	def test_an_unknown_reference_nobody_vouches_for_is_recorded_as_a_rejection(self):
		payload = {"transaction_reference": "T", "merchant_reference": "KBE-FORGED", "amount_received": "1.00", "transaction_status": "SUCCESS"}
		body = json.dumps(payload).encode()
		self.assertEqual(processing.handle_webhook(body, squad.signature_for(payload, "sandbox_sk_" + "z" * 24), client_ip="203.0.113.5")[0], 401)
		event = frappe.get_doc("Gateway Event", {"merchant_reference": "KBE-FORGED"})
		self.assertEqual((event.event_status, event.verified, event.gateway_account, event.client_ip, event.is_test), ("REJECTED_SIGNATURE", 0, None, "203.0.113.5", 0))
		self.assertIn("unknown reference", event.process_result)
		self.assertTrue(event.received_on)
		self.assertEqual(frappe.db.count("Gateway Transaction", {"our_ref": "KBE-FORGED"}), 0)

	def test_the_rejection_store_is_capped_per_hour_but_every_request_is_still_refused(self):
		with patch.object(processing, "REJECTED_STORE_CAP_PER_HOUR", 2):
			for i in range(4):
				payload = {"transaction_reference": f"T{i}", "merchant_reference": f"KBE-FLOOD-{i}", "amount_received": "1.00", "transaction_status": "SUCCESS"}
				self.assertEqual(processing.handle_webhook(json.dumps(payload).encode(), "0" * 128)[0], 401)
		self.assertEqual(frappe.db.count("Gateway Event", {"merchant_reference": ["like", "KBE-FLOOD-%"]}), 2)

	def test_switching_from_sandbox_to_live_with_a_session_in_flight(self):
		inv = self.bill(0, amount=10000)
		sandbox_txn = self.session("everything")  # issued by the sandbox account
		live_key = "sk_" + frappe.generate_hash(length=24)
		live = self.make_account(environment="live", key=live_key)
		self.settings(payment_mode="Off", active_gateway_account=live.name)  # the estate moves to live: ONLY in Estate Settings
		self.settings(payment_mode="Live")
		self.assertEqual(frappe.db.get_value("Estate Settings", self.company, "active_gateway_account"), live.name)

		def hook(reference, amount, key, ref):
			payload = {"transaction_reference": ref, "merchant_reference": reference, "amount_received": f"{amount:.2f}", "transaction_status": "SUCCESS"}
			frappe.set_user("Administrator")
			return processing.handle_webhook(json.dumps(payload).encode(), squad.signature_for(payload, key))

		# the sandbox session's payment signed with the LIVE key (the active account) is refused: a different account did not issue it
		self.assertEqual(hook(sandbox_txn.our_ref, sandbox_txn.gross_amount, live_key, "SQDX1")[0], 401)
		self.assertEqual(frappe.db.get_value("Gateway Transaction", sandbox_txn.name, "status"), "PENDING")
		# signed with the sandbox key that issued it: applied, although live is now active
		self.assertEqual(hook(sandbox_txn.our_ref, sandbox_txn.gross_amount, self.key, "SQDX2"), (200, "applied"))
		pe = frappe.get_doc("Payment Entry", frappe.db.get_value("Gateway Transaction", sandbox_txn.name, "payment_entry"))
		self.assertEqual((pe.gateway_account, pe.gateway_environment, pe.mode_of_payment), (self.account.name, "sandbox", "Squad (Sandbox)"))
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 0)
		# a new live session is issued by the live account and verified only by the live key
		self.bill(1, amount=5000)
		frappe.set_user("Administrator")
		live_txn = sessions.start_session(self.customer.name, self.unit.name, "everything", user=self.user())
		self.assertEqual((live_txn.gateway_account, live_txn.environment, live_txn.payment_mode), (live.name, "live", "Live"))
		self.assertEqual(hook(live_txn.our_ref, live_txn.gross_amount, self.key, "SQDX3")[0], 401)  # the old sandbox key cannot vouch for a live session
		self.assertEqual(hook(live_txn.our_ref, live_txn.gross_amount, live_key, "SQDX4"), (200, "applied"))
		# an unknown reference is vouched for only by the ACTIVE account's key now
		stranger = {"transaction_reference": "T", "merchant_reference": "KBE-ELSEWHERE", "amount_received": "1.00", "transaction_status": "SUCCESS"}
		self.assertEqual(processing.handle_webhook(json.dumps(stranger).encode(), squad.signature_for(stranger, live_key)), (200, "unknown reference"))
		self.assertEqual(processing.handle_webhook(json.dumps(stranger).encode(), squad.signature_for(stranger, self.key))[0], 401)

	def test_duplicate_webhook_posts_once(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		_, payload = self.pay(txn, ref="SQDSAME1")
		again = processing.handle_webhook(json.dumps(payload).encode(), squad.signature_for(payload, self.key))
		self.assertEqual(again, (200, "already resolved"))
		self.assertEqual(frappe.db.count("Payment Entry", {"gateway_account": self.account.name, "gateway_reference": "SQDSAME1", "docstatus": 1}), 1)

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
		self.assertEqual((pe.docstatus, pe.party, pe.paid_amount, pe.mode_of_payment), (1, self.customer.name, 10108.67, "Squad (Sandbox)"))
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
		self.assertEqual(gl[clearing], (10108.67, 0))  # all the money that arrived
		self.assertEqual(gl[recovered], (0, 101.09))
		self.assertEqual(gl[vat], (0, 7.58))
		lawma_payable = [a for a in gl if "LAWMA Fees Payable" in a]
		self.assertEqual(lawma_payable, [])
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 0)  # the invoice was reduced by the net only
		self.assertEqual(credit_mod.credit(self.customer.name), 0)  # the surcharge did not become credit

	def test_a_surcharge_free_payment_posts_without_deductions(self):
		self.settings(gateway_surcharge_percent=0)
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

	def test_squads_own_mismatch_status_is_recorded_too(self):
		self.bill(0)
		txn = self.session("everything")
		self.pay(txn, amount=5, status="MISMATCH")
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "MISMATCH")

	def test_exact_match_no_tolerance(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		(code, detail), _ = self.pay(txn, amount=txn.gross_amount + 0.01)
		self.assertEqual(detail, "mismatch recorded")

	def test_non_success_statuses_are_recorded_and_change_nothing(self):
		self.bill(0)
		txn = self.session("everything")
		self.assertEqual(self.pay(txn, status="EXPIRED")[0], (200, "recorded"))
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "PENDING")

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
		doc.secret_key = "sandbox_sk_" + frappe.generate_hash(length=24)
		with patch("frappe.sendmail") as mail:
			doc.save(ignore_permissions=True)
			self.mode("Demo")  # a mode change too
		recipients = [r for c in mail.call_args_list for r in c.kwargs["recipients"]]
		self.assertIn(frappe.db.get_value("User", manager, "email"), recipients)
		self.assertGreaterEqual(mail.call_count, 2)
		self.assertNotIn(doc.get_password("secret_key"), json.dumps([c.kwargs for c in mail.call_args_list]))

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
		kingsbay_live = self.make_account(environment="live")
		self.settings(payment_mode="Off", active_gateway_account=kingsbay_live.name)  # the estate has moved on
		(code, detail), _ = self.pay(txn)  # Squad's payment on the old account's URL and key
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
		self.assertEqual((sandbox_pe.mode_of_payment, sandbox_pe.gateway_environment, sandbox_pe.gateway_payment_mode), ("Squad (Sandbox)", "sandbox", "Demo"))
		live_key = "sk_" + frappe.generate_hash(length=24)
		live = self.make_account(environment="live", key=live_key)
		self.settings(active_gateway_account=live.name, payment_mode="Live")
		self.bill(1, amount=10000)
		frappe.set_user("Administrator")
		live_txn = sessions.start_session(self.customer.name, self.unit.name, "everything", user=self.user())
		payload = {"transaction_reference": "LIVE1", "merchant_reference": live_txn.our_ref, "amount_received": f"{live_txn.gross_amount:.2f}", "transaction_status": "SUCCESS"}
		self.assertEqual(processing.handle_webhook(json.dumps(payload).encode(), squad.signature_for(payload, live_key))[0], 200)
		live_pe = frappe.get_doc("Payment Entry", frappe.db.get_value("Gateway Transaction", live_txn.name, "payment_entry"))
		self.assertEqual((live_pe.mode_of_payment, live_pe.gateway_environment, live_pe.gateway_payment_mode), ("Squad", "live", "Live"))
		self.assertNotEqual(live_pe.paid_to, sandbox_pe.paid_to)  # sandbox money never lands in the live clearing account

	def test_receipt_shows_the_breakdown_and_the_demo_banner(self):
		from estate_ops.portal import documents

		self.bill(0, amount=10000)
		txn = self.session("everything")
		self.pay(txn)
		data = documents.receipt_data(frappe.db.get_value("Gateway Transaction", txn.name, "payment_entry"))
		self.assertEqual(data["breakdown"]["net"], "₦10,000")
		self.assertEqual((data["breakdown"]["fee"], data["breakdown"]["vat"], data["breakdown"]["gross"]), ("₦101.09", "₦7.58", "₦10,108.67"))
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
class TestRejectedWebhooks(Base):
	def reject(self, n=1, ip="203.0.113.7", is_test=False, signature="0" * 128, reference=None):
		out = []
		for i in range(n):
			payload = {"transaction_reference": f"T{i}", "merchant_reference": reference or f"KBE-REJ-{frappe.generate_hash(length=6)}", "amount_received": "1.00", "transaction_status": "SUCCESS"}
			out.append(processing.handle_webhook(json.dumps(payload).encode(), signature, client_ip=ip, is_test=is_test)[0])
		return out

	def events(self, **filters):
		return frappe.get_all("Gateway Event", filters={"event_status": "REJECTED_SIGNATURE", **filters}, fields=["merchant_reference", "client_ip", "received_on", "is_test", "process_result", "raw_payload", "verified"])

	def test_a_rejection_is_a_gateway_event_with_ip_time_and_reference_and_no_error_log_entry(self):
		errors_before = frappe.db.count("Error Log")
		self.assertEqual(self.reject(1, reference="KBE-ABC-20261111101010-xy123"), [401])
		(event,) = self.events(merchant_reference="KBE-ABC-20261111101010-xy123")
		self.assertEqual((event.client_ip, event.is_test, event.verified), ("203.0.113.7", 0, 0))
		self.assertIn("bad signature", event.process_result)
		self.assertLessEqual(abs((frappe.utils.now_datetime() - event.received_on).total_seconds()), 60)
		self.assertEqual(frappe.db.count("Error Log"), errors_before)  # not an application error

	def test_a_missing_signature_is_recorded_as_missing(self):
		self.reject(1, signature="", reference="KBE-MISSING")
		self.assertIn("missing signature", self.events(merchant_reference="KBE-MISSING")[0].process_result)

	def test_a_rejection_for_a_real_session_names_the_session_and_posts_nothing(self):
		inv = self.bill(0, amount=10000)
		txn = self.session("everything")
		payload = {"transaction_reference": "T", "merchant_reference": txn.our_ref, "amount_received": f"{txn.gross_amount:.2f}", "transaction_status": "SUCCESS"}
		self.assertEqual(processing.handle_webhook(json.dumps(payload).encode(), "f" * 128, client_ip="198.51.100.9")[0], 401)
		self.assertEqual(self.events(merchant_reference=txn.our_ref)[0].client_ip, "198.51.100.9")
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "PENDING")
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 10000)

	def test_nothing_that_looks_like_a_key_or_a_signature_is_ever_stored(self):
		secret = "sandbox_sk_" + "A1b2C3d4E5" * 3
		livekey = "sk_live_" + "Zz9Yy8Xx7W" * 2
		signature = "deadbeef" * 16  # a 128-character hex signature
		payload = {"transaction_reference": "T", "merchant_reference": "KBE-LEAK-" + secret, "amount_received": "1.00", "transaction_status": "SUCCESS",
			"note": f"my key is {secret} and {livekey}", "blob": "QUJD" * 20}
		processing.handle_webhook(json.dumps(payload).encode(), signature, client_ip="203.0.113.7")
		stored = json.dumps(frappe.get_all("Gateway Event", filters={"event_status": "REJECTED_SIGNATURE"}, fields=["*"]), default=str)
		for needle in (secret, livekey, signature, "A1b2C3d4E5A1b2C3d4E5", "QUJD" * 20, "Zz9Yy8Xx7WZz9Yy8Xx7W"):
			self.assertNotIn(needle, stored)
		self.assertIn("[redacted]", stored)
		self.assertEqual(processing.scrub("KBE-HOUSE17UNIT2-20261110121212-abcde"), "KBE-HOUSE17UNIT2-20261110121212-abcde")  # our own references are left alone

	def test_no_burst_no_alert_and_the_threshold_is_exclusive(self):
		with patch("estate_ops.payments.gateway.email_system_managers") as mail:
			self.reject(10)  # exactly the default threshold of 10: not "more than"
		mail.assert_not_called()

	def test_more_than_ten_in_an_hour_alerts_once_even_with_notifications_off(self):
		manager = self.user("System Manager")
		frappe.db.set_value("User", manager, "email", f"sm.{frappe.generate_hash(length=5)}@example.com")
		self.settings(notifications_enabled=0)
		with patch("frappe.sendmail") as mail:
			self.reject(11, ip="203.0.113.50")
			self.reject(5, ip="203.0.113.51")  # still inside the same hour: no second alert
		self.assertEqual(mail.call_count, 1)
		kwargs = mail.call_args.kwargs
		self.assertIn(frappe.db.get_value("User", manager, "email"), kwargs["recipients"])
		self.assertIn("11", kwargs["subject"])
		self.assertIn("203.0.113.50 (11)", kwargs["message"])
		self.assertNotRegex(kwargs["message"], r"sk_|[A-Za-z0-9+/=_]{40,}")  # nothing key-like in the alert
		self.assertEqual(frappe.db.count("Gateway Change Log", {"what": "Webhook rejection alert"}), 1)

	def test_the_alert_can_repeat_after_an_hour_and_the_threshold_is_editable(self):
		with patch("frappe.sendmail") as mail:
			self.reject(11)
			self.assertEqual(mail.call_count, 1)
			frappe.db.set_value("Gateway Change Log", {"what": "Webhook rejection alert"}, "creation", add_to_date(now_datetime(), hours=-2), update_modified=False)
			self.reject(1)
			self.assertEqual(mail.call_count, 2)  # an hour has passed: the next rejection in a burst alerts again
		frappe.db.delete("Gateway Event", {"event_status": "REJECTED_SIGNATURE"})
		frappe.db.delete("Gateway Change Log", {"what": "Webhook rejection alert"})
		self.settings(webhook_rejection_alert_threshold=3)
		with patch("frappe.sendmail") as mail:
			self.reject(3)
			mail.assert_not_called()
			self.reject(1)  # the fourth is more than 3
			self.assertEqual(mail.call_count, 1)
		with self.assertRaises(frappe.ValidationError):
			self.settings(webhook_rejection_alert_threshold=0)

	def test_older_rejections_do_not_count_towards_a_burst(self):
		self.reject(8)
		for name in frappe.get_all("Gateway Event", filters={"event_status": "REJECTED_SIGNATURE"}, pluck="name"):
			frappe.db.set_value("Gateway Event", name, "received_on", add_to_date(now_datetime(), hours=-3), update_modified=False)
		with patch("frappe.sendmail") as mail:
			self.reject(5)  # 5 in the last hour + 8 older ones: not a burst
		mail.assert_not_called()

	def test_smoke_tests_are_recorded_as_tests_and_never_count_or_alert(self):
		with patch("frappe.sendmail") as mail:
			self.assertEqual(set(self.reject(30, ip="127.0.0.1", is_test=True)), {401})
		mail.assert_not_called()
		self.assertEqual(len(self.events(is_test=1)), 30)
		self.assertEqual(len(self.events(is_test=0)), 0)
		with patch("frappe.sendmail") as mail:
			self.reject(11)  # real ones still count on their own
		self.assertEqual(mail.call_count, 1)

	def test_the_smoke_test_header_is_honoured_only_from_this_machine(self):
		from types import SimpleNamespace

		def hit(ip, header):
			frappe.local.request = SimpleNamespace(args={}, get_data=lambda: json.dumps({"merchant_reference": f"KBE-HDR-{ip}"}).encode(),
				headers={squad.SIGNATURE_HEADER: "0" * 128, **({processing.SMOKE_TEST_HEADER: "1"} if header else {})}, method="POST")
			frappe.local.request_ip = ip
			frappe.local.response = frappe._dict()
			try:
				with patch("frappe.get_request_header", side_effect=lambda k, default=None: frappe.local.request.headers.get(k, default)):
					squad.webhook()
			finally:
				frappe.local.request = None
			return frappe.local.response.get("http_status_code")

		self.assertEqual(hit("127.0.0.1", True), 401)
		self.assertEqual(hit("203.0.113.9", True), 401)  # an outsider claiming to be a test
		self.assertEqual(hit("203.0.113.10", False), 401)
		by_ip = {e.client_ip: e.is_test for e in self.events()}
		self.assertEqual(by_ip, {"127.0.0.1": 1, "203.0.113.9": 0, "203.0.113.10": 0})  # only the local one is a test; the claim from outside is ignored
		with patch("frappe.sendmail") as mail:
			for i in range(12):
				frappe.local.request = SimpleNamespace(args={}, get_data=lambda i=i: json.dumps({"merchant_reference": f"KBE-FLOOD-{i}"}).encode(),
					headers={squad.SIGNATURE_HEADER: "0" * 128, processing.SMOKE_TEST_HEADER: "1"}, method="POST")
				frappe.local.request_ip = "198.51.100.77"
				frappe.local.response = frappe._dict()
				with patch("frappe.get_request_header", side_effect=lambda k, default=None: frappe.local.request.headers.get(k, default)):
					squad.webhook()
			frappe.local.request = None
		self.assertEqual(mail.call_count, 1)  # a flood from outside that carries the header still alerts

	def test_rejected_events_are_trimmed_after_90_days(self):
		self.reject(1, reference="KBE-OLD")
		name = frappe.db.get_value("Gateway Event", {"merchant_reference": "KBE-OLD"}, "name")
		frappe.db.set_value("Gateway Event", name, "creation", add_to_date(now_datetime(), days=-100), update_modified=False)
		GatewayEvent.clear_old_logs(365)
		self.assertFalse(frappe.db.exists("Gateway Event", name))

	def test_the_threshold_field_is_in_the_payments_section_for_system_managers(self):
		field = frappe.get_meta("Estate Settings").get_field("webhook_rejection_alert_threshold")
		self.assertEqual((field.permlevel, field.default, field.fieldtype), (1, "10", "Int"))
		self.assertTrue(field.description.strip())


# --- the transfer-account pool (ported from v1: create-pool / pool-status) -----------------------------------------------------------------
class TestPool(Base):
	def gw(self, target=5, mock=0, created=0):
		account = self.make_account(mock=mock)
		account.target_pool_size = target
		account.save(ignore_permissions=True)
		if created:
			account.db_set("pool_accounts_created", created)
		return account

	def run_pool(self, name, count=None):
		said = []
		with patch("estate_ops.payments.pool.time.sleep") as sleep:
			result = pool_mod.provision(name, count, say=said.append)
		return result, said, sleep

	def real_response(self, payload=None, ok=True):
		class Resp:
			def json(self_inner):
				return payload if payload is not None else {"status": 200, "success": True, "message": "Success"}

		return Resp()

	def test_the_fields_exist_with_the_right_shape_and_no_hard_coded_size(self):
		meta = frappe.get_meta("Estate Payment Gateway")
		target = meta.get_field("target_pool_size")
		self.assertEqual((target.fieldtype, target.default, bool(target.non_negative)), ("Int", "0", True))
		self.assertTrue(target.description.strip())
		self.assertIn("same moment", target.description)
		for name in ("pool_accounts_created", "last_pool_top_up"):
			self.assertEqual(meta.get_field(name).read_only, 1)
		self.assertEqual({p.role for p in meta.permissions if p.write}, {"System Manager"})  # editable by a System Manager only
		self.assertEqual(self.account.target_pool_size, 0)  # nothing is assumed: the number is configuration, not code

	def test_provisioning_to_the_target_in_mock_mode_makes_no_squad_call(self):
		account = self.gw(target=5, mock=1)
		with patch("requests.request", side_effect=AssertionError("network!")):
			result, said, sleep = self.run_pool(account.name)
		self.assertEqual(result, {"requested": 5, "created": 5, "failed": 0})
		self.assertEqual([c.args[0] for c in sleep.call_args_list], [0.25] * 4)  # 250 ms between calls, none after the last
		account.reload()
		self.assertEqual(account.pool_accounts_created, 5)
		self.assertTrue(account.last_pool_top_up)
		self.assertEqual([l for l in said if l.strip().startswith("[")][0].strip()[:9], "[1/5] OK:")

	def test_an_explicit_count_ignores_the_target_and_nothing_is_done_when_already_at_target(self):
		account = self.gw(target=2, mock=1)
		result, _, _ = self.run_pool(account.name, 3)
		self.assertEqual(result["created"], 3)
		account.reload()
		self.assertEqual(account.pool_accounts_created, 3)
		result, said, sleep = self.run_pool(account.name)  # already above the target
		self.assertEqual(result, {"requested": 0, "created": 0, "failed": 0})
		sleep.assert_not_called()

	def test_only_the_shortfall_is_provisioned(self):
		account = self.gw(target=5, mock=1, created=3)
		result, _, _ = self.run_pool(account.name)
		self.assertEqual(result["requested"], 2)
		self.assertEqual(frappe.db.get_value("Estate Payment Gateway", account.name, "pool_accounts_created"), 5)

	def test_real_mode_posts_an_object_body_with_the_bearer_key_and_counts_only_real_successes(self):
		account = self.gw(target=4, mock=0)
		replies = iter([
			self.real_response(), self.real_response({"status": 400, "success": False, "message": "Merchant is not profiled for this feature"}),
			self.real_response({"status": 200, "success": False, "message": "odd"}), self.real_response(),
		])
		sent = []

		def fake(method, url, headers=None, data=None, timeout=None):
			sent.append((method, url, headers, data, timeout))
			return next(replies)

		with patch("requests.request", side_effect=fake):
			result, said, _ = self.run_pool(account.name)
		self.assertEqual(result, {"requested": 4, "created": 2, "failed": 2})
		self.assertEqual({(m, u, d, t) for m, u, _h, d, t in sent}, {("POST", "https://sandbox-api-d.squadco.com/virtual-account/create-dynamic-virtual-account", "{}", 30)})  # body {} never []
		self.assertEqual(sent[0][2]["Authorization"], f"Bearer {self.key}")
		self.assertEqual(frappe.db.get_value("Estate Payment Gateway", account.name, "pool_accounts_created"), 2)
		self.assertTrue(any("FAIL: status=400 message=Merchant is not profiled" in l for l in said))
		self.assertNotIn(self.key, "\n".join(said))  # a key is never shown

	def test_a_transport_failure_is_one_failed_call_and_the_rest_carry_on(self):
		import requests as real_requests

		account = self.gw(target=3, mock=0)
		answers = [real_requests.ConnectionError("down"), self.real_response(), self.real_response()]

		def fake(*args, **kwargs):
			value = answers.pop(0)
			if isinstance(value, Exception):
				raise value
			return value

		with patch("requests.request", side_effect=fake):
			result, said, _ = self.run_pool(account.name)
		self.assertEqual(result, {"requested": 3, "created": 2, "failed": 1})
		self.assertTrue(any("FAIL" in l and "Squad request failed" in l for l in said))

	def test_each_top_up_is_logged_and_a_target_change_too(self):
		account = self.gw(target=2, mock=1)
		self.run_pool(account.name)
		account.reload()
		account.target_pool_size = 8
		account.save(ignore_permissions=True)
		whats = [l.what for l in frappe.get_all("Gateway Change Log", filters={"gateway_account": account.name}, fields=["what"])]
		self.assertIn("Pool top-up", whats)
		self.assertIn("Target pool size changed", whats)

	def test_pool_status_says_plainly_when_squad_cannot_tell(self):
		account = self.gw(target=5, mock=0, created=3)
		with patch("requests.request", side_effect=lambda *a, **k: self.real_response({"status": 404, "success": False, "message": "not found", "data": None})):
			report = pool_mod.status(account.name)
		self.assertEqual((report["known"], report["squad_count"], report["recorded"], report["target"]), (False, None, 3, 5))
		self.assertIn("UNKNOWN", report["text"])
		self.assertIn("no endpoint", report["text"])

	def test_pool_status_uses_squads_count_when_it_gives_one(self):
		account = self.gw(target=5, mock=0)
		with patch("requests.request", return_value=self.real_response({"status": 200, "success": True, "data": {"count": 7}})):
			report = pool_mod.status(account.name)
		self.assertEqual((report["known"], report["squad_count"]), (True, 7))
		self.assertIn("7", report["text"])
		rows = {"status": 200, "success": True, "data": {"rows": [1, 2, 3]}}
		with patch("requests.request", return_value=self.real_response(rows)):
			self.assertEqual(pool_mod.status(account.name)["squad_count"], 3)
		mock_account = self.gw(target=1, mock=1)
		self.assertFalse(pool_mod.status(mock_account.name)["known"])  # mock mode asks nothing

	def test_the_commands_are_registered(self):
		from estate_ops import commands as cmds

		self.assertEqual({"squad-create-pool", "squad-pool-status"} <= {c.name for c in cmds.commands}, True)
		create = next(c for c in cmds.commands if c.name == "squad-create-pool")
		self.assertEqual([p.name for p in create.params], ["gateway", "count"])
		self.assertFalse(create.params[1].required)  # N is optional: omitted means "up to the target"

	def test_the_desk_button_needs_a_system_manager_and_runs_the_same_logic_in_the_background(self):
		account = self.gw(target=4, mock=1)
		frappe.set_user("Administrator")
		with patch("frappe.enqueue") as enqueue:
			out = account.top_up_pool()
		self.assertTrue(out["started"])
		self.assertIn("4 account(s)", out["message"])
		self.assertEqual((enqueue.call_args.args[0], enqueue.call_args.kwargs["gateway_name"], enqueue.call_args.kwargs["count"]), ("estate_ops.payments.pool.provision", account.name, None))
		account.db_set("pool_accounts_created", 4)
		with patch("frappe.enqueue") as enqueue:
			again = frappe.get_doc("Estate Payment Gateway", account.name).top_up_pool()
		self.assertFalse(again["started"])
		enqueue.assert_not_called()
		frappe.set_user(self.user("Estate Administrator"))
		with self.assertRaises(frappe.PermissionError):
			account.top_up_pool()

	def test_the_desk_form_asks_for_confirmation_before_topping_up(self):
		js = open(frappe.get_app_path("estate_ops", "estate_ops", "doctype", "estate_payment_gateway", "estate_payment_gateway.js")).read()
		self.assertIn("Top up pool to target", js)
		self.assertIn("frappe.confirm", js)
		self.assertLess(js.index("frappe.confirm"), js.index('frm.call("top_up_pool")'))  # the call is inside the confirmation
		self.assertIn('has_role("System Manager")', js)

	# -- exhaustion -------------------------------------------------------------------------------------------
	def prepare(self):
		"""Something to pay and a Demo tester to pay it (set up before any mail is patched: a mode change is itself an alert)."""
		self.bill(0, amount=10000)
		self.last_user = self.user()
		self.mode("Demo", [self.last_user])
		frappe.set_user("Administrator")

	def exhaust(self, message="Squad could not issue a transfer account: No available virtual account in the pool"):
		from estate_ops.payments.providers import GatewayError

		if not hasattr(self, "_prepared"):
			self.prepare()
			self._prepared = True
		with patch("estate_ops.payments.squad.SquadAdapter.create_transfer_session", side_effect=GatewayError(message)):
			with self.assertRaises(frappe.ValidationError) as caught:
				sessions.start_session(self.customer.name, self.unit.name, "everything", user=self.last_user)
		return str(caught.exception)

	def test_when_no_pool_account_is_free_the_resident_is_told_payments_are_busy(self):
		errors = frappe.db.count("Error Log")
		self.assertIn("Payments are busy, please try again in a few minutes.", self.exhaust())
		failed = frappe.get_all("Gateway Transaction", filters={"status": "FAILED", "customer": self.customer.name}, fields=["our_ref", "last_error", "gateway_account", "unit", "gross_amount", "resolved_on", "environment"])
		self.assertEqual(len(failed), 1)
		self.assertIn("No available virtual account", failed[0].last_error)  # the reason is kept
		self.assertEqual((failed[0].gateway_account, failed[0].unit, failed[0].gross_amount, failed[0].environment), (self.account.name, self.unit.name, 10108.67, "sandbox"))
		self.assertTrue(failed[0].our_ref.startswith("KBE-"))
		self.assertEqual(frappe.db.count("Error Log"), errors)  # a busy pool is not an application error

	def test_exhaustion_alerts_the_system_managers_once_an_hour_even_with_notifications_off(self):
		manager = self.user("System Manager")
		frappe.db.set_value("User", manager, "email", f"sm.{frappe.generate_hash(length=5)}@example.com")
		self.settings(notifications_enabled=0)
		self.prepare()
		self._prepared = True
		with patch("frappe.sendmail") as mail:
			self.exhaust()
			self.exhaust()  # a second failure inside the hour
		self.assertEqual(mail.call_count, 1)
		kwargs = mail.call_args.kwargs
		self.assertIn(frappe.db.get_value("User", manager, "email"), kwargs["recipients"])
		self.assertIn("Top up pool to target", kwargs["message"])  # suggests the top-up
		self.assertIn("squad-create-pool", kwargs["message"])
		self.assertNotRegex(kwargs["message"], r"sk_|[A-Za-z0-9+/=_]{40,}")
		frappe.db.set_value("Gateway Change Log", {"what": "Pool exhausted alert"}, "creation", add_to_date(now_datetime(), hours=-2), update_modified=False)
		with patch("frappe.sendmail") as mail:
			self.exhaust()
		self.assertEqual(mail.call_count, 1)  # an hour has passed: alert again
		self.assertEqual(frappe.db.count("Gateway Transaction", {"status": "FAILED", "customer": self.customer.name}), 3)

	def test_other_failures_get_the_generic_message_no_alert_and_are_still_recorded(self):
		errors = frappe.db.count("Error Log")
		self.prepare()
		self._prepared = True
		with patch("frappe.sendmail") as mail:
			message = self.exhaust("Squad could not issue a transfer account: You are not profiled for this feature")
		self.assertIn("We couldn't set up your transfer account just now", message)
		self.assertNotIn("busy", message)
		mail.assert_not_called()
		self.assertEqual(frappe.db.count("Gateway Transaction", {"status": "FAILED", "customer": self.customer.name}), 1)
		self.assertEqual(frappe.db.count("Error Log"), errors + 1)  # a real fault is an Error Log entry

	def test_what_counts_as_exhaustion(self):
		for text in ("No available virtual account", "Pool exhausted", "no free account", "NONE AVAILABLE", "Virtual account pool is empty"):
			self.assertTrue(pool_mod.is_exhausted(text), text)
		for text in ("You are not profiled for this feature", "Merchant is not profiled for the pool feature", "Invalid amount", "timeout", ""):
			self.assertFalse(pool_mod.is_exhausted(text), text)

	def test_a_failed_attempt_is_not_reused_and_the_next_one_works(self):
		self.exhaust()
		txn = sessions.start_session(self.customer.name, self.unit.name, "everything", user=self.last_user)  # the pool has accounts again (mock)
		self.assertEqual(txn.status, "PENDING")
		self.assertEqual(frappe.db.count("Gateway Transaction", {"status": "FAILED", "customer": self.customer.name}), 1)
		self.assertIn("FAILED", frappe.get_meta("Gateway Transaction").get_field("status").options)


# --- what the pay page calls (token link and logged-in) ---------------------------------------------------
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
		self.assertEqual((quote["net"], quote["base_fee"], quote["vat"], quote["gross"]), (10000, 101.09, 7.58, 10108.67))
		session = pay_portal.confirm(self.unit.name, "everything", token=self.token())
		self.assertEqual((session["status"], session["gross"], session["net"], session["banner"]), ("PENDING", 10108.67, 10000, None))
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
		for text in ("Pay online", "DEMO - no real money", "Pay everything owed", "Pay another amount", "Total to transfer", "Payment processing fee"):
			self.assertIn(text, html)
		off = frappe.render_template(
			"templates/includes/estate_pay_screen.html",
			{"gateway": {"available": False}, "owed": 5000, "credit_text": "", "choices": [], "customer": self.customer.name, "naira": fmt, "csrf_token": "tok", "payment": {"type": "none"}},
		)
		self.assertNotIn("Pay online", off)  # Off: the old screen, no Pay button anywhere
		self.assertIn("Online payment isn't available on this account yet", off)  # and never the estate's bank account


# --- the missed-webhook job ----------------------------------------------------------------------------
class TestJobs(Base):
	def expire(self, txn, minutes=10):
		frappe.db.set_value("Gateway Transaction", txn.name, "expires_at", add_to_date(now_datetime(), minutes=-minutes))

	def test_expiry_with_a_late_success_found_by_the_query_job(self):
		inv = self.bill(0, amount=10000)
		txn = self.session("everything")
		self.expire(txn)
		self.logged(txn, ref="SQDLATE")
		jobs.expire_and_query()
		txn.reload()
		self.assertEqual((txn.status, txn.squad_transaction_ref), ("SUCCESS", "SQDLATE"))  # the same path as the webhook
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 0)
		self.assertEqual(frappe.db.get_value("Gateway Event", {"merchant_reference": txn.our_ref, "processed": 1}, "source"), "webhook log")
		self.assertEqual(squad.MOCK_DELETED_LOGS, ["SQDLATE"])  # taken off Squad's list only after posting

	def test_a_query_success_with_no_amount_or_a_different_amount_is_never_assumed(self):
		inv = self.bill(0, amount=10000)
		for found in (None, Decimal("9999.99"), Decimal("10108.68")):
			txn = self.session("everything")
			self.expire(txn)
			squad.MOCK_QUERY_RESULTS[txn.our_ref] = [{"status": "SUCCESS", "gateway_ref": "SQDODD", "amount": found}]
			self.addCleanup(squad.MOCK_QUERY_RESULTS.clear)
			jobs.expire_and_query()
			row = frappe.db.get_value("Gateway Transaction", txn.name, ["status", "payment_entry", "last_error", "retry_count"], as_dict=True)
			self.assertEqual((row.status, row.payment_entry), ("NEEDS_REVIEW", None), found)
			self.assertIn("nothing was posted", row.last_error)
			self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 10000)  # nothing posted
			jobs.retry_unposted()  # and it is not retried automatically
			self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "NEEDS_REVIEW")
			frappe.db.set_value("Gateway Transaction", txn.name, {"status": "EXPIRED"})  # let the next iteration open a fresh session
		self.assertEqual(frappe.db.count("Gateway Event", {"merchant_reference": txn.our_ref, "source": "query job"}), 1)

	def test_a_review_item_from_the_query_job_is_in_the_accountants_daily_list(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		self.expire(txn)
		squad.MOCK_QUERY_RESULTS[txn.our_ref] = [{"status": "SUCCESS", "gateway_ref": "SQDODD", "amount": None}]
		self.addCleanup(squad.MOCK_QUERY_RESULTS.clear)
		jobs.expire_and_query()
		self.settings(notifications_enabled=1)
		accountant = self.user("Finance Office")
		with patch("frappe.sendmail") as mail:
			jobs.daily_report()
		sent = [c for c in mail.call_args_list if accountant in (c.kwargs.get("recipients") or [])]
		self.assertTrue(sent and txn.name in sent[0].kwargs["message"] and "no amount" in sent[0].kwargs["message"])

	def test_an_exact_log_entry_posts(self):
		inv = self.bill(0, amount=10000)
		txn = self.session("everything")
		self.expire(txn)
		self.logged(txn, ref="SQDEXACT")
		jobs.expire_and_query()
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "SUCCESS")

	# -- the missed-webhook rule (29 Nov): post only if Squad says SUCCESS, the amount matches exactly, the KBE reference
	#    matches exactly and nothing is recorded yet; anything else records nothing and flags the Finance Office.
	def flagged(self, txn, rows, setup=None):
		inv = frappe.get_doc("Sales Invoice", self.inv_name)
		accountant = self.user("Finance Office")
		self.expire(txn)
		squad.MOCK_QUERY_RESULTS[txn.our_ref] = rows
		self.addCleanup(squad.MOCK_QUERY_RESULTS.clear)
		if setup:
			setup()
		with patch("frappe.sendmail") as mail:
			jobs.expire_and_query()
		sent = [c for c in mail.call_args_list if accountant in (c.kwargs.get("recipients") or [])]
		return inv, sent

	def test_a_different_kbe_reference_is_never_posted_and_is_flagged_with_both_references(self):
		self.inv_name = self.bill(0, amount=10000).name
		txn = self.session("everything")
		self.settings(notifications_enabled=0)  # a staff alert: sent whatever the resident switch says
		inv, sent = self.flagged(txn, [{"status": "SUCCESS", "reference": "KBE-OTHER-20260101000000-zzzzz", "amount": Decimal(str(txn.gross_amount))}])
		row = frappe.db.get_value("Gateway Transaction", txn.name, ["status", "payment_entry"], as_dict=True)
		self.assertEqual((row.status, row.payment_entry), ("NEEDS_REVIEW", None))
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 10000)
		self.assertEqual(len(sent), 1)
		self.assertIn(txn.our_ref, sent[0].kwargs["message"])
		self.assertIn("KBE-OTHER-20260101000000-zzzzz", sent[0].kwargs["message"])
		with patch("frappe.sendmail") as mail:
			jobs.expire_and_query()  # one flag per case, not one per run
			jobs.retry_unposted()
		self.assertFalse([c for c in mail.call_args_list if "not posted" in (c.kwargs.get("subject") or "")])

	def test_a_row_without_an_amount_is_flagged_not_posted(self):
		self.inv_name = self.bill(0, amount=10000).name
		txn = self.session("everything")
		inv, sent = self.flagged(txn, [{"status": "SUCCESS", "amount": None}])
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "NEEDS_REVIEW")
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 10000)
		self.assertTrue(sent and "no amount" in sent[0].kwargs["message"])

	def test_a_wrong_amount_is_flagged_not_posted(self):
		self.inv_name = self.bill(0, amount=10000).name
		txn = self.session("everything")
		inv, sent = self.flagged(txn, [{"status": "SUCCESS", "amount": Decimal(str(txn.gross_amount)) - 1}])
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "NEEDS_REVIEW")
		self.assertEqual(len(sent), 1)

	def test_a_payment_already_recorded_is_never_posted_twice(self):
		self.inv_name = self.bill(0, amount=10000).name
		txn = self.session("everything")
		self.pay(txn)  # the webhook did arrive: posted once
		txn.reload()
		first = txn.payment_entry
		self.assertTrue(first)
		frappe.db.set_value("Gateway Transaction", txn.name, "status", "PENDING")  # e.g. a status that went back (should never happen)
		_inv, sent = self.flagged(txn, [{"status": "SUCCESS", "amount": Decimal(str(txn.gross_amount))}])
		self.assertEqual(frappe.db.count("Payment Entry", {"gateway_transaction": txn.name, "docstatus": 1}), 1)
		self.assertTrue(sent and first in sent[0].kwargs["message"])

	def test_two_good_success_rows_are_flagged_as_a_possible_double_payment(self):
		self.inv_name = self.bill(0, amount=10000).name
		txn = self.session("everything")
		row = {"status": "SUCCESS", "amount": Decimal(str(txn.gross_amount))}
		_inv, sent = self.flagged(txn, [dict(row), dict(row)])
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, ["status", "payment_entry"], as_dict=True).payment_entry, None)
		self.assertTrue(sent and "double payment" in sent[0].kwargs["message"])

	def test_after_an_outage_the_log_is_read_and_an_unexpired_session_is_posted(self):
		inv = self.bill(0, amount=10000)
		txn = self.session("everything")  # not expired
		squad.MOCK_QUERY_RESULTS[txn.our_ref] = [{"status": "SUCCESS"}]  # Squad's verify shows it, but the re-query alone never posts
		self.addCleanup(squad.MOCK_QUERY_RESULTS.clear)
		jobs.expire_and_query()
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "PENDING")
		self.logged(txn, ref="SQDOUT")  # the missed webhook is now in Squad's log: posted on the very next run, expired or not
		jobs.expire_and_query()
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "SUCCESS")
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 0)

	def test_straight_after_a_deploy_every_open_session_is_checked_but_none_is_expired_early(self):
		self.bill(0, amount=10000)
		paid, quiet = self.session("everything"), None
		self.logged(paid, ref="SQDDEP")
		jobs.reconcile_after_deploy()
		self.assertEqual(frappe.db.get_value("Gateway Transaction", paid.name, "status"), "SUCCESS")
		self.bill(1, amount=5000)
		quiet = self.session("everything")
		jobs.reconcile_after_deploy()  # nothing found for it and it has not expired: stays open
		self.assertEqual(frappe.db.get_value("Gateway Transaction", quiet.name, "status"), "PENDING")

	# -- Squad's webhook error log (the primary path)
	def log_setup(self, amount=10000):
		self.inv_name = self.bill(0, amount=amount).name
		return self.session("everything")

	def run_job(self):
		accountant = self.user("Finance Office")
		with patch("frappe.sendmail") as mail:
			jobs.expire_and_query()
		return [c for c in mail.call_args_list if accountant in (c.kwargs.get("recipients") or [])]

	def test_a_logged_payment_is_posted_as_the_gateway_user_then_deleted_from_squads_log(self):
		txn = self.log_setup()
		self.logged(txn, ref="REFPOST1")
		self.assertEqual(self.run_job(), [])
		txn.reload()
		pe = frappe.get_doc("Payment Entry", txn.payment_entry)
		self.assertEqual((txn.status, pe.gateway_reference, pe.gateway_our_reference, pe.owner), ("SUCCESS", "REFPOST1", txn.our_ref, service_user.USER))
		self.assertEqual(squad.MOCK_DELETED_LOGS, ["REFPOST1"])
		self.assertEqual(squad.MOCK_WEBHOOK_LOGS, [])
		jobs.expire_and_query()  # nothing left to do, nothing posted twice
		self.assertEqual(frappe.db.count("Payment Entry", {"gateway_transaction": txn.name, "docstatus": 1}), 1)

	def test_a_logged_payment_already_recorded_is_deleted_without_posting_again(self):
		txn = self.log_setup()
		self.pay(txn, ref="REFSAME1")  # the webhook did get through
		txn.reload()
		first = txn.payment_entry
		self.logged(txn, ref="REFSAME1")
		self.assertEqual(self.run_job(), [])
		self.assertEqual(frappe.db.count("Payment Entry", {"gateway_transaction": txn.name, "docstatus": 1}), 1)
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "payment_entry"), first)
		self.assertEqual(squad.MOCK_DELETED_LOGS, ["REFSAME1"])

	def test_a_cancelled_payment_entry_is_not_a_recorded_payment(self):
		txn = self.log_setup()
		self.pay(txn, ref="REFCANC1")
		txn.reload()
		self.assertTrue(jobs._already_recorded(txn))  # live entry: recorded
		with as_user(self.user("Estate Administrator")):  # cancelling is a human's act: the gateway user cannot cancel
			frappe.get_doc("Payment Entry", txn.payment_entry).cancel()
		txn.reload()
		self.assertTrue(txn.payment_entry)  # the session still points at the cancelled entry ...
		self.assertFalse(jobs._already_recorded(txn))  # ... but it no longer counts as recorded

	def test_a_success_session_whose_entry_was_cancelled_gets_a_quiet_reversed_outcome(self):
		txn = self.log_setup()
		self.logged(txn, ref="REFREV1")
		self.assertEqual(self.run_job(), [])  # posted by the job, entry deleted from Squad's log
		txn.reload()
		pe = txn.payment_entry
		with as_user(self.user("Estate Administrator")):  # cancelling is a human's act: the gateway user cannot cancel
			frappe.get_doc("Payment Entry", pe).cancel()
		squad.MOCK_DELETED_LOGS.clear()
		self.logged(txn, ref="REFREV1")  # the same Squad payment shows up in the error log again
		self.assertEqual(self.run_job(), [])  # quiet: no email to the accountant
		self.assertEqual(squad.MOCK_DELETED_LOGS, ["REFREV1"])  # and the entry is taken off Squad's list, so it cannot crowd out real ones
		self.assertEqual(squad.MOCK_WEBHOOK_LOGS, [])
		self.run_job()  # nothing left: quiet the second time too
		txn.reload()
		self.assertEqual(txn.status, "SUCCESS")
		self.assertEqual(frappe.db.count("Payment Entry", {"gateway_transaction": txn.name, "docstatus": 1}), 0)  # nothing re-posted
		self.assertEqual(frappe.db.get_value("Payment Entry", pe, "docstatus"), 2)
		events = frappe.get_all("Gateway Event", filters={"squad_transaction_ref": "REFREV1", "process_result": ["like", "reversed%"]}, pluck="process_result")
		self.assertEqual(len(events), 1, events)  # remembered once
		self.assertIn("reversed, not re-posted", events[0])
		self.assertIn("REFREV1", frappe.db.get_value("Gateway Event", {"squad_transaction_ref": "REFREV1", "process_result": ["like", "reversed%"]}, "raw_payload"))  # the full payload is kept

	def test_a_different_squad_payment_for_a_closed_session_is_flagged_not_reversed(self):
		txn = self.log_setup()
		self.logged(txn, ref="REFREV2")
		self.run_job()
		txn.reload()
		with as_user(self.user("Estate Administrator")):  # cancelling is a human's act: the gateway user cannot cancel
			frappe.get_doc("Payment Entry", txn.payment_entry).cancel()
		self.logged(txn, ref="REFOTHER2")  # a different Squad reference for the same closed session
		sent = self.run_job()
		self.assertEqual(len(sent), 1)  # the Finance Office is told, once
		self.assertEqual(frappe.db.count("Payment Entry", {"gateway_transaction": txn.name, "docstatus": 1}), 0)
		self.assertEqual(squad.MOCK_DELETED_LOGS, ["REFREV2"])  # only the first, genuine one was cleared earlier; the other stays
		self.assertEqual([r["transaction_ref"] for r in squad.MOCK_WEBHOOK_LOGS], ["REFOTHER2"])

	def test_a_flag_on_an_expired_session_from_the_log_emails_once_over_two_runs(self):
		txn = self.log_setup()
		self.expire(txn, minutes=60)
		jobs.expire_and_query()  # nothing in Squad's log: the session expires
		txn.reload()
		self.assertEqual(txn.status, "EXPIRED")
		self.logged(txn, ref="REFLATE1")  # a late payment for it appears in the error log
		first = self.run_job()
		second = self.run_job()
		self.assertEqual((len(first), len(second)), (1, 0))  # one email per Squad entry, not one per run
		self.assertEqual(frappe.db.count("Payment Entry", {"gateway_transaction": txn.name, "docstatus": 1}), 0)
		self.assertEqual([r["transaction_ref"] for r in squad.MOCK_WEBHOOK_LOGS], ["REFLATE1"])  # kept for a person to decide
		self.assertEqual(frappe.db.count("Gateway Event", {"squad_transaction_ref": "REFLATE1", "process_result": ["like", "flagged%"]}), 1)

	def test_a_requery_flag_emails_once_even_if_the_session_is_checked_again(self):
		txn = self.log_setup()
		self.expire(txn)
		squad.MOCK_QUERY_RESULTS[txn.our_ref] = [{"status": "SUCCESS", "amount": Decimal(str(txn.gross_amount))}]
		self.addCleanup(squad.MOCK_QUERY_RESULTS.clear)
		first = self.run_job()
		frappe.db.set_value("Gateway Transaction", txn.name, "status", "PENDING")  # whatever put it back in the queue: the check runs again
		second = self.run_job()
		self.assertEqual((len(first), len(second)), (1, 0))
		self.assertEqual(frappe.db.count("Gateway Event", {"merchant_reference": txn.our_ref, "source": "query job", "process_result": ["like", "flagged%"]}), 2)

	def test_the_adapter_reads_every_page_of_squads_log_not_just_the_first_100(self):
		real = self.make_account(mock=0)
		adapter = squad.SquadAdapter(real)
		total, calls = 250, []

		def fake(method, path, body=None):
			calls.append(path)
			page = int(path.split("page=")[1].split("&")[0])
			rows = [{"id": f"i{n}", "transaction_ref": f"REF{n:04d}", "payload": {}} for n in range((page - 1) * 100, min(page * 100, total))]
			return {"success": True, "data": {"count": total, "rows": rows}}

		with patch.object(adapter, "_request", side_effect=fake):
			entries = adapter.webhook_logs()
		self.assertEqual((len(entries), len(calls)), (250, 3))
		self.assertEqual((entries[0]["squad_ref"], entries[-1]["squad_ref"]), ("REF0000", "REF0249"))
		self.assertFalse(adapter.log_truncated)

	def test_a_log_longer_than_the_cap_is_reported_not_silently_cut(self):
		real = self.make_account(mock=0)
		adapter = squad.SquadAdapter(real)
		adapter.LOG_MAX_PAGES = 2  # instance override, 200 entries

		def fake(method, path, body=None):
			rows = [{"id": "x", "transaction_ref": f"R{path[-12:]}{n}", "payload": {}} for n in range(100)]
			return {"success": True, "data": {"count": 999, "rows": rows}}

		with patch.object(adapter, "_request", side_effect=fake):
			entries = adapter.webhook_logs()
		self.assertEqual(len(entries), 200)
		self.assertTrue(adapter.log_truncated)

	def test_a_logged_payment_that_fails_the_rule_posts_nothing_keeps_the_entry_and_flags_once(self):
		cases = {
			"wrong amount": dict(amount=Decimal("9999.99")),
			"no amount": dict(payload={"principal_amount": None}),
			"other KBE reference": dict(payload={"merchant_reference": "KBE-NOPE-20260101000000-zzzzz"}),
			"no KBE reference": dict(payload={"merchant_reference": "", "transaction_reference": "REFX"}),
			"status not SUCCESS": dict(payload={"transaction_status": "MISMATCH"}),
			"verify does not show SUCCESS": dict(verify=False),
		}
		for label, kw in cases.items():
			squad.MOCK_WEBHOOK_LOGS.clear()
			squad.MOCK_QUERY_RESULTS.clear()
			frappe.db.sql("update `tabGateway Transaction` set status = 'EXPIRED' where status in ('PENDING', 'MISMATCH', 'NEEDS_REVIEW')")
			txn = self.log_setup()
			ref = "REF" + str(abs(hash(label)))[:8]
			self.logged(txn, ref=ref, **kw)
			sent = self.run_job()
			row = frappe.db.get_value("Gateway Transaction", txn.name, ["status", "payment_entry"], as_dict=True)
			self.assertIsNone(row.payment_entry, label)
			self.assertEqual(frappe.db.get_value("Sales Invoice", self.inv_name, "outstanding_amount"), 10000, label)
			self.assertEqual(squad.MOCK_DELETED_LOGS, [], label)  # the entry stays on Squad's list
			self.assertEqual(len(squad.MOCK_WEBHOOK_LOGS), 1, label)
			self.assertEqual(len(sent), 1, label)
			self.assertIn(ref, sent[0].kwargs["message"], label)  # Squad's reference
			if label not in ("other KBE reference", "no KBE reference"):
				self.assertIn(txn.our_ref, sent[0].kwargs["message"], label)  # ours
			self.assertEqual(self.run_job(), [], label)  # flagged once, not on every run

	def test_a_failed_posting_keeps_the_log_entry(self):
		txn = self.log_setup()
		self.logged(txn, ref="REFFAIL1")
		with patch("estate_ops.payments.processing.post_payment_entry", side_effect=Exception("boom")):
			self.run_job()
		self.assertEqual(squad.MOCK_DELETED_LOGS, [])
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "NEEDS_REVIEW")

	def test_when_squads_log_cannot_be_read_nothing_happens(self):
		txn = self.log_setup()
		with patch("estate_ops.payments.squad.SquadAdapter.webhook_logs", side_effect=GatewayError("down")):
			jobs.expire_and_query()
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "PENDING")

	def test_the_requery_alone_never_posts_even_with_an_amount(self):
		txn = self.log_setup()
		self.expire(txn)
		squad.MOCK_QUERY_RESULTS[txn.our_ref] = [{"status": "SUCCESS", "amount": Decimal(str(txn.gross_amount))}]
		self.addCleanup(squad.MOCK_QUERY_RESULTS.clear)
		sent = self.run_job()
		row = frappe.db.get_value("Gateway Transaction", txn.name, ["status", "payment_entry"], as_dict=True)
		self.assertEqual((row.status, row.payment_entry), ("NEEDS_REVIEW", None))
		self.assertEqual(len(sent), 1)

	def test_the_live_webhook_has_committed_the_payment_before_it_answers_200(self):
		txn = self.log_setup()
		seen = []
		real_commit = frappe.db.commit

		def spy():
			row = frappe.db.get_value("Gateway Transaction", txn.name, ["status", "payment_entry"], as_dict=True)
			seen.append(bool(row and row.status == "SUCCESS" and row.payment_entry))
			return real_commit()

		with patch.object(frappe.db, "commit", side_effect=spy):
			out = self.pay(txn)
		self.assertEqual(out[0][0], 200)
		# a commit happened after the Payment Entry was posted and before the answer, so nothing after the 200 can undo it
		self.assertTrue(seen and seen[-1], seen)

	def test_expiry_without_a_payment_marks_it_expired(self):
		self.bill(0)
		txn = self.session("everything")
		self.expire(txn)
		jobs.expire_and_query()
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "EXPIRED")

	def test_a_session_inside_its_grace_is_left_alone(self):
		self.bill(0)
		txn = self.session("everything")
		self.expire(txn, minutes=2)  # expired 2 minutes ago: within the 5 minute grace
		jobs.expire_and_query()
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "PENDING")

	def test_a_mismatched_session_that_runs_out_expires(self):
		self.bill(0)
		txn = self.session("everything")
		self.pay(txn, amount=1)
		self.expire(txn)
		jobs.expire_and_query()
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "EXPIRED")

	def test_when_squad_cannot_be_reached_a_session_is_not_wrongly_expired(self):
		self.bill(0)
		txn = self.session("everything")
		self.expire(txn)
		from estate_ops.payments.providers import GatewayError

		with patch("estate_ops.payments.squad.SquadAdapter.query_reference", side_effect=GatewayError("down")):
			jobs.expire_and_query()
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "PENDING")

	def test_daily_report_lists_expired_and_open_sessions_to_the_accountant(self):
		self.bill(0)
		txn = self.session("everything")
		self.expire(txn)
		jobs.expire_and_query()
		self.settings(notifications_enabled=1)
		accountant = self.user("Finance Office")
		with patch("frappe.sendmail") as mail:
			jobs.daily_report()
		self.assertTrue(any(accountant in (c.kwargs.get("recipients") or []) and txn.name in c.kwargs["message"] for c in mail.call_args_list))
		self.settings(notifications_enabled=0)
		with patch("frappe.sendmail") as mail:
			jobs.daily_report()
		mail.assert_not_called()  # held back while notifications are off

	def test_old_webhook_events_are_trimmed_after_365_days(self):
		self.bill(0)
		txn = self.session("everything")
		self.pay(txn, status="EXPIRED")
		name = frappe.db.get_value("Gateway Event", {"merchant_reference": txn.our_ref}, "name")
		GatewayEvent.clear_old_logs(365)
		self.assertTrue(frappe.db.exists("Gateway Event", name))
		frappe.db.set_value("Gateway Event", name, "creation", add_to_date(now_datetime(), days=-400), update_modified=False)
		GatewayEvent.clear_old_logs(365)
		self.assertFalse(frappe.db.exists("Gateway Event", name))


# --- the mock test command --------------------------------------------------------------------------------
class TestMockWebhookCommand(Base):
	def run_command(self, reference, amount=None):
		import click

		from estate_ops.commands import fire_test_webhook

		try:
			code, detail = fire_test_webhook(reference, "SUCCESS", amount)
			return frappe._dict(exit_code=0, output=f"HTTP {code}: {detail}")
		except click.ClickException as e:
			return frappe._dict(exit_code=1, output=e.format_message())

	def test_fires_a_correctly_signed_webhook_through_the_real_code_path(self):
		inv = self.bill(0, amount=10000)
		txn = self.session("everything")
		result = self.run_command(txn.our_ref)
		self.assertEqual(result.exit_code, 0, result.output)
		self.assertIn("HTTP 200: applied", result.output)
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 0)
		self.assertNotIn(self.key, result.output)

	def test_a_wrong_amount_test_webhook_is_a_mismatch(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		self.assertIn("mismatch recorded", self.run_command(txn.our_ref, 5).output)

	def test_refuses_a_real_account(self):
		self.bill(0)
		txn = self.session("everything")
		frappe.db.set_value("Estate Payment Gateway", self.account.name, "mock_mode", 0)
		result = self.run_command(txn.our_ref)
		self.assertNotEqual(result.exit_code, 0)
		self.assertIn("not in mock mode", result.output)


# --- the adapter itself (no network) --------------------------------------------------------------------------
class TestSquadAdapter(Base):
	def test_urls_follow_the_environment(self):
		self.assertEqual(squad.base_url("sandbox"), "https://sandbox-api-d.squadco.com")
		self.assertEqual(squad.base_url("live"), "https://api-d.squadco.com")

	def test_mock_mode_makes_no_network_call(self):
		with patch("requests.request", side_effect=AssertionError("network!")):
			out = squad.SquadAdapter(self.account).create_transfer_session(1_010_866, 2400, "KBE-X-1", "a@b.c")
			self.assertEqual(squad.SquadAdapter(self.account).query_reference("KBE-X-1"), [])
		self.assertEqual(out["expected_amount"], "10108.66")

	def test_real_mode_posts_kobo_integers_with_the_bearer_key_and_an_object_for_empty_bodies(self):
		real = self.make_account(mock=0)
		adapter = squad.SquadAdapter(real)
		sent = {}

		class Resp:
			def json(self):
				return {"success": True, "data": {"account_number": "0123456789", "account_name": "N", "bank": "GTBank", "expected_amount": "10108.66", "expires_at": "2099-01-01T00:00:00Z"}}

		def fake(method, url, headers=None, data=None, timeout=None):
			sent.update(method=method, url=url, headers=headers, data=data, timeout=timeout)
			return Resp()

		with patch("requests.request", side_effect=fake):
			adapter.create_transfer_session(1_010_866, 2400, "KBE-X-1", "a@b.c")
			self.assertEqual(sent["url"], "https://sandbox-api-d.squadco.com/virtual-account/initiate-dynamic-virtual-account")
			self.assertEqual(json.loads(sent["data"]), {"amount": 1010866, "duration": 2400, "transaction_ref": "KBE-X-1", "email": "a@b.c"})
			self.assertEqual(sent["headers"]["Authorization"], f"Bearer {self.key}")
			self.assertEqual(sent["timeout"], 30)
			adapter._request("POST", "/anything", {})
			self.assertEqual(sent["data"], "{}")  # never "[]"

	def test_squad_refusal_becomes_a_gateway_error(self):
		from estate_ops.payments.providers import GatewayError

		real = self.make_account(mock=0)

		class Resp:
			def json(self):
				return {"success": False, "message": "You are not profiled for this feature"}

		with patch("requests.request", return_value=Resp()):
			with self.assertRaises(GatewayError):
				squad.SquadAdapter(real).create_transfer_session(100, 60, "KBE-X-2", "a@b.c")

	def test_test_connection_in_mock_mode_calls_nothing(self):
		with patch("requests.request", side_effect=AssertionError("network!")):
			self.assertIn("no call was made", self.account.test_connection()["message"])


# --- two webhooks at the same instant: committed data, two real database connections ----------------------------------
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
		key = "sandbox_sk_" + frappe.generate_hash(length=24)
		account = frappe.get_doc({"doctype": "Estate Payment Gateway", "gateway_id": f"race-squad-{tag}", "account_name": f"Race Squad {tag}", "environment": "sandbox", "mock_mode": 1, "secret_key": key, "enabled": 1, "companies": [{"company": company}]}).insert(ignore_permissions=True)
		invoice = make_invoice(company, customer.name, unit.name, first_of(0), 10000)
		snapshot = fees.settings_for(company)
		out = fees.compute_with(fees.to_kobo(10000), snapshot)
		txn = frappe.get_doc(
			{
				"doctype": "Gateway Transaction", "our_ref": f"KBE-RACE-{tag}", "status": "PENDING", "gateway_account": account.name, "environment": "sandbox",
				"payment_mode": "Demo", "company": company, "customer": customer.name, "unit": unit.name, "purpose": "everything",
				"allocation": json.dumps([{"invoice": invoice.name, "amount": 10000}]), "net_amount": 10000, "base_fee": naira(out["base_fee"]),
				"fee_vat": naira(out["vat"]), "gross_amount": naira(out["gross"]), "settings_snapshot": json.dumps(snapshot),
				"expires_at": add_to_date(now_datetime(), minutes=30),
			}
		).insert(ignore_permissions=True)
		payload = {"transaction_reference": f"SQDRACE{tag}", "merchant_reference": txn.our_ref, "amount_received": f"{txn.gross_amount:.2f}", "transaction_status": "SUCCESS"}
		raw, sig = json.dumps(payload).encode(), squad.signature_for(payload, key)
		frappe.db.commit()
		results, barrier = [], threading.Barrier(2)

		def worker():
			frappe.init(site=site)
			frappe.connect()
			try:
				barrier.wait(timeout=20)
				results.append(processing.handle_webhook(raw, sig))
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
		self.assertEqual(sorted(r[1] for r in results), ["already resolved", "applied"])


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
def call_endpoint(payload, signature, ip="203.0.113.9"):
	"""POST to the real whitelisted endpoint function exactly as Frappe serves it to an anonymous caller (Guest)."""
	from werkzeug.test import EnvironBuilder
	from werkzeug.wrappers import Request

	frappe.set_user("Guest")
	try:
		builder = EnvironBuilder(method="POST", data=json.dumps(payload), headers={"x-squad-encrypted-body": signature, "Content-Type": "application/json"}, environ_base={"REMOTE_ADDR": ip})
		frappe.local.request = Request(builder.get_environ())
		frappe.local.request_ip = ip
		frappe.local.response = frappe._dict()
		out = squad.webhook()
		return out, frappe.local.response.get("http_status_code"), frappe.session.user
	finally:
		frappe.set_user("Administrator")


class TestServiceUserAndRealEndpoint(Base):
	def signed(self, txn, amount=None, status="SUCCESS", ref=None, date="2026-11-12T10:18:12.027Z"):
		payload = {
			"session_id": None, "transaction_status": status, "merchant_reference": txn.our_ref,
			"merchant_amount": f"{(amount if amount is not None else txn.gross_amount):.2f}", "amount_received": f"{(amount if amount is not None else txn.gross_amount):.2f}",
			"transaction_reference": ref or f"REF{frappe.generate_hash(length=14).upper()}", "email": "x@example.com", "merchant_id": "SBTEST", "sub_merchant_id": None,
			"transaction_type": "dynamic_virtual_account", "date": date, "sender_name": "FLEXSOURCE TEST",
		}  # the shape of the first real Squad sandbox webhook (docs/squad-sandbox-payloads.md)
		return payload, squad.signature_for(payload, self.key)

	def test_the_endpoint_is_open_to_guests(self):
		frappe.set_user("Guest")
		try:
			frappe.is_whitelisted(squad.webhook)  # raises PermissionError if a Guest may not call it
		finally:
			frappe.set_user("Administrator")

	def test_a_signed_webhook_as_guest_posts_a_payment_entry_as_the_payment_gateway_user(self):
		inv = self.bill(0, amount=10000)
		txn = self.session("everything")
		payload, signature = self.signed(txn)
		out, status, user_after = call_endpoint(payload, signature)
		self.assertEqual((status, out["detail"]), (200, "applied"))
		self.assertEqual(user_after, "Guest")  # the caller's identity is put back
		txn.reload()
		self.assertEqual(txn.status, "SUCCESS")
		pe = frappe.get_doc("Payment Entry", txn.payment_entry)
		self.assertEqual(pe.docstatus, 1)
		self.assertEqual((pe.owner, pe.modified_by), (service_user.USER, service_user.USER))  # the audit trail says "Payment Gateway"
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 0)
		event = frappe.get_doc("Gateway Event", {"merchant_reference": txn.our_ref})
		self.assertEqual((event.owner, event.client_ip, event.processed), (service_user.USER, "203.0.113.9", 1))  # the client IP is recorded on every event

	def test_the_payment_entry_carries_every_id(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		payload, signature = self.signed(txn, ref="REFABC123")
		call_endpoint(payload, signature)
		pe = frappe.get_doc("Payment Entry", frappe.db.get_value("Gateway Transaction", txn.name, "payment_entry"))
		self.assertEqual(pe.reference_no, "REFABC123")  # ERPNext's own Reference No = Squad's transaction reference
		self.assertEqual(str(pe.reference_date), "2026-11-12")  # the payment date (Squad's `date`), not the day we posted
		self.assertEqual((pe.gateway_our_reference, pe.gateway_reference, pe.gateway_transaction), (txn.our_ref, "REFABC123", txn.name))
		self.assertEqual((pe.gateway_sender_name, pe.unit), ("FLEXSOURCE TEST", self.unit.name))
		gl = frappe.get_all("GL Entry", filters={"voucher_no": pe.name, "is_cancelled": 0}, fields=["account", "against_voucher"], limit=1)
		self.assertTrue(gl)

	def test_the_real_webhook_shape_parses(self):
		norm = squad.SquadAdapter(self.account).parse_webhook(
			{"transaction_status": "SUCCESS", "merchant_reference": "KBE-X-1", "amount_received": "92999.75", "transaction_reference": "REFACRVK1KGA1794478691506",
			 "sender_name": "Flexsource Solutions Limited", "date": "2026-11-12T10:18:12.027Z"}
		)
		self.assertEqual((norm["gateway_ref"], str(norm["amount"]), norm["sender_name"], norm["sender_bank"]), ("REFACRVK1KGA1794478691506", "92999.75", "Flexsource Solutions Limited", None))
		self.assertEqual(norm["paid_at"].strftime("%Y-%m-%d"), "2026-11-12")

	def test_a_squad_query_row_never_supplies_squads_reference(self):
		row = {"transaction_status": "SUCCESS", "transaction_reference": "KBE-OUR-REF", "created_at": "2026-11-12T10:18:12.027Z", "refund": None}
		live = self.make_account(mock=0)
		with patch.object(squad.SquadAdapter, "_request", return_value={"success": True, "data": {"count": 1, "rows": [row]}}):
			rows = squad.SquadAdapter(live).query_reference("KBE-OUR-REF")
		self.assertEqual((rows[0]["status"], rows[0]["gateway_ref"], rows[0]["amount"]), ("SUCCESS", None, None))  # our own reference, no amount

	def test_a_bad_signature_as_guest_posts_nothing(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		payload, _ = self.signed(txn)
		out, status, _user = call_endpoint(payload, "0" * 128)
		self.assertEqual(status, 401)
		self.assertIsNone(frappe.db.get_value("Gateway Transaction", txn.name, "payment_entry"))

	def test_the_10_minute_job_as_the_scheduler_posts_as_the_payment_gateway_user(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		frappe.db.set_value("Gateway Transaction", txn.name, "expires_at", add_to_date(now_datetime(), minutes=-10))
		self.logged(txn, ref="SQDSCHED")
		frappe.set_user("Administrator")  # the scheduler's user
		jobs.expire_and_query()
		self.assertEqual(frappe.session.user, "Administrator")
		txn.reload()
		self.assertEqual(txn.status, "SUCCESS")
		pe = frappe.get_doc("Payment Entry", txn.payment_entry)
		self.assertEqual(pe.owner, service_user.USER)
		self.assertEqual((pe.reference_no, pe.gateway_our_reference), ("SQDSCHED", txn.our_ref))

	def test_the_retry_job_posts_as_the_payment_gateway_user(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		payload, signature = self.signed(txn)
		with patch("estate_ops.payments.processing.post_payment_entry", side_effect=RuntimeError("ledger locked")):
			call_endpoint(payload, signature)
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "NEEDS_REVIEW")
		frappe.set_user("Administrator")
		jobs.retry_unposted()
		txn.reload()
		self.assertEqual(txn.status, "SUCCESS")
		self.assertEqual(frappe.db.get_value("Payment Entry", txn.payment_entry, "owner"), service_user.USER)

	def test_the_receipt_is_queued_when_a_payment_is_posted_by_a_guest_webhook(self):
		self.bill(0, amount=10000)
		txn = self.session("everything")
		payload, signature = self.signed(txn)
		with patch("estate_ops.whatsapp.notify._enqueue") as queued:
			call_endpoint(payload, signature)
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
		jobs.expire_and_query()
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "status"), "EXPIRED")
		self.assertEqual(self.history(txn), ["PENDING", "EXPIRED"])

	def test_a_failed_attempt_is_kept_linked_with_history(self):
		self.bill(0, amount=10000)
		self.mode("Demo", [self.user("Estate Administrator")])
		user = frappe.get_doc("Estate Settings", self.company).demo_testers[0].user
		with patch("estate_ops.payments.squad.SquadAdapter.create_transfer_session", side_effect=GatewayError("Squad down")):
			with self.assertRaises(frappe.ValidationError):
				sessions.start_session(self.customer.name, self.unit.name, "everything", user=user)
		failed = frappe.get_all("Gateway Transaction", filters={"status": "FAILED", "customer": self.customer.name}, fields=["name", "unit"])
		self.assertEqual(len(failed), 1)
		self.assertEqual(failed[0].unit, self.unit.name)
		self.assertEqual(self.history(frappe._dict(name=failed[0].name)), ["FAILED"])

	def test_a_transaction_without_customer_and_unit_is_refused(self):
		doc = frappe.get_doc(
			{"doctype": "Gateway Transaction", "our_ref": "KBE-NOBODY-20261112000000-aaaaa", "status": "PENDING", "gateway_account": self.account.name, "environment": "sandbox",
			 "payment_mode": "Demo", "company": self.company, "purpose": "everything", "allocation": "[]", "net_amount": 1, "base_fee": 0, "fee_vat": 0, "gross_amount": 1,
			 "settings_snapshot": "{}", "dva_account_number": "0", "expires_at": now_datetime()}
		)
		with self.assertRaises(frappe.ValidationError):
			doc.insert(ignore_permissions=True)

	def test_reference_no_is_mandatory_for_bank_transfer_and_squad_modes(self):
		from erpnext.accounts.party import get_party_account

		accts = accounting.ensure_for(self.company, self.account.name, "sandbox")

		def entry(reference_no):
			return frappe.get_doc(
				{
					"doctype": "Payment Entry", "payment_type": "Receive", "company": self.company, "posting_date": today(), "party_type": "Customer", "party": self.customer.name,
					"mode_of_payment": accounting.MODE_SANDBOX, "paid_from": get_party_account("Customer", self.customer.name, self.company), "paid_to": accts["clearing"],
					"paid_amount": 500, "received_amount": 500, "reference_no": reference_no, "reference_date": today(),
				}
			)

		with self.assertRaises(frappe.ValidationError) as caught:
			entry("").insert(ignore_permissions=True)
		self.assertIn("Reference No is required for Squad (Sandbox)", str(caught.exception))
		entry("BANK-REF-1").insert(ignore_permissions=True)

	def test_the_subscriber_payment_log_lists_attempts_with_both_references(self):
		from estate_ops.estate_ops.report.subscriber_payment_log import subscriber_payment_log as report

		self.bill(0, amount=10000)
		paid = self.session("everything")
		self.pay(paid, ref="REFLOG1")
		frappe.db.set_value("Gateway Transaction", self.session("ahead", amount=23000).name, "expires_at", add_to_date(now_datetime(), minutes=-10))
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
		self.assertEqual((refs["ours"], refs["squad"]), (txn.our_ref, "REFRCPT9"))

	def test_a_payment_recorded_by_hand_shows_its_reference_no(self):
		from estate_ops.portal import documents

		pe = self.add_credit(5000)
		refs = documents.payment_references(pe)
		self.assertEqual((refs["ours"], refs["squad"], refs["reference"]), (None, None, "T"))
		self.assertEqual(documents.reference_text(refs), "T")

	def test_the_transfer_window_minimum_is_15(self):
		for bad in (4, 14):
			with self.assertRaises(frappe.ValidationError):
				self.settings(transfer_session_minutes=bad)
		self.settings(transfer_session_minutes=15)
		self.assertEqual(gateway.clamp(1, 15, 1440), 15)
