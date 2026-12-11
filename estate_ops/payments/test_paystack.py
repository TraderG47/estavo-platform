"""Phase 5b: Paystack "Pay with Transfer" as the second payment gateway. Mock mode and patched HTTP only: no test ever calls Paystack.

The two gateways are named as the estate sees them: the "Squad Payment Gateway" and the "Paystack Payment Gateway"."""

import json
import time
from decimal import Decimal
from unittest.mock import MagicMock, patch

import frappe
from frappe.utils import add_to_date, now_datetime

from estate_ops.payments import accounting, fees, gateway, jobs, paystack, processing, sessions
from estate_ops.payments import test_payments as tp
from estate_ops.payments.providers import GatewayError, get_adapter, provider_label
from estate_ops.payments.service_user import as_gateway
from estate_ops.payments.squad import SquadAdapter

SQUAD_NAME, PAYSTACK_NAME = "Squad Payment Gateway", "Paystack Payment Gateway"


def kobo(naira):
	return fees.to_kobo(naira)


class PBase(tp.Base):
	"""A Squad Payment Gateway (self.account, active) and a Paystack Payment Gateway (self.paystack), each with its own keys and fees."""

	def setUp(self):
		super().setUp()
		self.addCleanup(paystack.MOCK_VERIFY.clear)
		self.addCleanup(paystack.MOCK_ERRORS.clear)
		self.secret = "sk_test_" + frappe.generate_hash(length=24)
		self.whsec = "whsec_" + frappe.generate_hash(length=24)
		self.paystack = self.make_paystack()

	def make_paystack(self, environment="sandbox", mock=1, key=None, whsec="default", **extra):
		tag = frappe.generate_hash(length=6)
		key = key or (self.secret if environment == "sandbox" else "sk_live_" + frappe.generate_hash(length=24))
		doc = {
			"doctype": "Estate Payment Gateway", "account_name": PAYSTACK_NAME, "gateway_id": f"test-paystack-{tag}", "provider": "Paystack", "environment": environment,
			"mock_mode": mock, "secret_key": key, "enabled": 1, "companies": [{"company": self.company}], **extra,
		}
		if whsec:
			doc["webhook_signing_secret"] = self.whsec if whsec == "default" else whsec
		return frappe.get_doc(doc).insert(ignore_permissions=True)

	def use(self, account):
		self.settings(active_gateway_account=account.name)

	def ps_pay(self, txn, event="charge.success", scheme="both", amount=None, status="success", currency="NGN", verify=True, t=None, whsec=None, key=None, tamper=False, ip=None, verify_amount=None, reason="Successful"):
		"""A Paystack webhook (signed with either or both schemes) for a session, and the verify answer Paystack would give."""
		account = frappe.get_doc("Estate Payment Gateway", txn.gateway_account)
		gross = Decimal(str(txn.gross_amount))
		data = {"id": 7_000_000 + int(frappe.generate_hash(length=5), 16) % 1_000_000, "reference": txn.our_ref, "amount": kobo(amount if amount is not None else gross), "currency": currency,
			"channel": "bank_transfer", "status": status, "gateway_response": reason, "authorization": {"sender_name": "A PAYER", "sender_bank": "Some Bank"}}
		if verify:
			paystack.MOCK_VERIFY[txn.our_ref] = {**data, "amount": kobo(verify_amount if verify_amount is not None else (amount if amount is not None else gross))}
		raw = json.dumps({"event": event, "data": data}).encode()
		headers = {"current": "", "legacy": ""}
		if scheme in ("current", "both"):
			headers["current"] = paystack.sign_current(raw, whsec or self.whsec, t=t)
		if scheme in ("legacy", "both"):
			headers["legacy"] = paystack.sign_legacy(raw, key or account.get_password("secret_key"))
		if tamper:
			raw = raw.replace(b'"amount": ', b'"amount": 1')
		frappe.set_user("Guest")
		try:
			return paystack.handle_webhook(raw, headers, ip), data
		finally:
			frappe.set_user("Administrator")

	def ps_session(self, **kw):
		self.use(self.paystack)
		return self.session(**kw)

	def entries(self, txn):
		return frappe.get_all("Payment Entry", filters={"gateway_our_reference": txn.our_ref, "docstatus": 1}, fields=["name", "mode_of_payment", "gateway_reference", "paid_amount"])


# -- the fee formula ---------------------------------------------------------------------------------------------------

class TestPaystackFees(PBase):
	def test_the_four_worked_examples(self):
		for net, fee, gross in ((1000, 16, 1016), (10_000, 254, 10_254), (15_000, 330, 15_330), (200_000, 2000, 202_000)):
			out = fees.compute_paystack(kobo(net))
			self.assertEqual((out["fee"], out["gross"], out["net"]), (kobo(fee), kobo(gross), kobo(net)), net)

	def test_the_total_is_a_whole_naira_and_the_estate_never_gets_less_than_the_net(self):
		for net_kobo in (123_457, 250_001, 999_999, 1_234_567, 7_654_321):
			out = fees.compute_paystack(net_kobo)
			self.assertEqual(out["gross"] % 100, 0)
			self.assertEqual(out["net"] + out["base_fee"] + out["vat"], out["gross"])
			rate_fee = out["gross"] * 0.015 + (10_000 if out["gross"] >= 250_000 else 0)
			self.assertGreaterEqual(out["gross"] - min(rate_fee, 200_000) + 1, net_kobo)  # after Paystack's own fee the estate keeps the net (to the kobo)

	def test_the_flat_fee_is_waived_under_the_threshold_and_charged_from_it(self):
		under, over = fees.compute_paystack(kobo(2400)), fees.compute_paystack(kobo(2500))
		self.assertEqual(under["fee"], kobo(37))  # 2400/0.985 = 2436.55 -> 2437
		self.assertGreater(over["fee"], kobo(100))

	def test_vat_on_the_fee_when_it_is_switched_on(self):
		out = fees.compute_paystack(kobo(10_000), vat_enabled=True, vat_percent=7.5)
		self.assertGreater(out["vat"], 0)
		self.assertEqual(out["fee"], out["base_fee"] + out["vat"])
		self.assertGreater(out["gross"], fees.compute_paystack(kobo(10_000))["gross"])

	def test_the_account_carries_its_own_schedule_and_the_session_snapshots_it(self):
		self.use(self.paystack)
		quote = sessions.quote(self.company, 10_000)
		self.assertEqual((quote["fee"], quote["gross"]), (254.0, 10_254.0))
		self.bill(1, amount=10_000)
		txn = self.session()
		self.assertEqual(txn.gross_amount, 10_254.0)
		self.assertEqual(json.loads(txn.settings_snapshot)["model"], "paystack")
		frappe.db.set_value("Estate Payment Gateway", self.paystack.name, "fee_percent", 3)  # a later change never touches a PENDING session
		self.assertEqual(frappe.db.get_value("Gateway Transaction", txn.name, "gross_amount"), 10_254.0)
		self.assertTrue(processing._consistent(frappe.get_doc("Gateway Transaction", txn.name)))

	def test_a_squad_account_gives_the_same_results_after_the_fee_schedule_moves(self):
		"""The migration patch copies Estate Settings' values onto the Squad account: every amount stays exactly as before."""
		from estate_ops.patches import gateway_fee_schedule

		self.settings(gateway_surcharge_percent=1.2, gateway_surcharge_cap=800, surcharge_vat_enabled=1, surcharge_vat_percent=7.5)
		self.assertEqual(int(frappe.db.get_value("Estate Payment Gateway", self.account.name, "own_fee_schedule")), 0)  # a Squad account starts on Estate Settings
		nets = (500, 1000, 2500, 10_000, 55_555, 200_000, 1_000_000)
		before = [sessions.quote(self.company, n) for n in nets]
		gateway_fee_schedule.execute()
		row = frappe.db.get_value("Estate Payment Gateway", self.account.name, ["own_fee_schedule", "fee_percent", "fee_cap", "fee_vat_enabled", "fee_vat_percent", "fee_flat"], as_dict=True)
		self.assertEqual((int(row.own_fee_schedule), float(row.fee_percent), float(row.fee_cap), int(row.fee_vat_enabled), float(row.fee_vat_percent), float(row.fee_flat)), (1, 1.2, 800.0, 1, 7.5, 0.0))
		self.assertEqual([sessions.quote(self.company, n) for n in nets], before)
		self.assertNotIn("model", fees.settings_for(self.company))  # Squad's own formula
		self.settings(gateway_surcharge_percent=5)  # Estate Settings no longer decides for an account with its own schedule
		self.assertEqual([sessions.quote(self.company, n) for n in nets], before)
		gateway_fee_schedule.execute()  # safe to re-run
		self.assertEqual(float(frappe.db.get_value("Estate Payment Gateway", self.account.name, "fee_percent")), 1.2)  # (not copied again from the changed Estate Settings)
		self.assertEqual(float(frappe.db.get_value("Estate Payment Gateway", self.paystack.name, "fee_percent")), 1.5)  # a Paystack account is never touched by it

	def test_a_squad_account_without_a_schedule_still_follows_estate_settings(self):
		self.settings(gateway_surcharge_percent=2, gateway_surcharge_cap=500, surcharge_vat_enabled=0)
		self.assertEqual(sessions.quote(self.company, 1000)["fee"], fees.to_naira(fees.compute(kobo(1000), 2, kobo(500), False)["fee"]))


# -- the account: keys, secrets, window --------------------------------------------------------------------------------

class TestPaystackAccount(PBase):
	def test_the_account_is_named_as_a_payment_gateway(self):
		self.assertEqual(provider_label("Squad"), SQUAD_NAME)
		self.assertEqual(provider_label("Paystack"), PAYSTACK_NAME)
		self.assertEqual(self.paystack.account_name, PAYSTACK_NAME)
		self.assertEqual(self.paystack.provider, "Paystack")

	def test_test_and_live_keys_only_on_the_matching_environment(self):
		with self.assertRaises(frappe.ValidationError):
			self.make_paystack(environment="sandbox", key="sk_live_" + "a" * 20)
		with self.assertRaises(frappe.ValidationError):
			self.make_paystack(environment="live", key="sk_test_" + "a" * 20)
		self.assertEqual(self.make_paystack(environment="live", mock=1).environment, "live")
		with self.assertRaises(frappe.ValidationError):
			self.make_paystack(environment="sandbox", key="rk_live_" + "a" * 20, whsec="default")
		with self.assertRaises(frappe.ValidationError):
			self.make_paystack(key="not-a-paystack-key")

	def test_a_squad_key_cannot_go_on_a_paystack_account_nor_a_paystack_key_on_a_squad_one(self):
		with self.assertRaises(frappe.ValidationError):
			self.make_paystack(key="sandbox_sk_" + "a" * 20)
		with self.assertRaises(frappe.ValidationError):
			self.make_account(environment="live", key="sk_test_" + "a" * 20)  # sk_ also starts a live Squad key; a Paystack one is still refused
		with self.assertRaises(frappe.ValidationError):
			self.make_account(environment="sandbox", key="rk_test_" + "a" * 20)

	def test_a_restricted_key_needs_the_webhook_signing_secret_to_save(self):
		with self.assertRaises(frappe.ValidationError) as caught:
			self.make_paystack(key="rk_test_" + "a" * 20, whsec=None)
		self.assertIn("whsec_", str(caught.exception))
		account = self.make_paystack(key="rk_test_" + "b" * 20)
		self.assertEqual(account.get_password("secret_key"), "rk_test_" + "b" * 20)
		with self.assertRaises(frappe.ValidationError):
			self.make_paystack(key="rk_test_" + "c" * 20, whsec="not-whsec")

	def test_a_restricted_key_whose_prefix_shows_no_environment_is_allowed(self):
		account = self.make_paystack(key="rk_" + "d" * 24)
		self.assertEqual(account.environment, "sandbox")

	def test_moving_an_account_without_a_signing_secret_to_a_restricted_key_is_refused(self):
		account = self.make_paystack(whsec=None)
		account.secret_key = "rk_test_" + "e" * 20
		with self.assertRaises(frappe.ValidationError):
			account.save(ignore_permissions=True)
		# The refused save already stamped a new "modified" on the in-memory copy, so a second save of the same copy would
		# be rejected as stale. The desk reloads the form after an error; do the same.
		account = frappe.get_doc("Estate Payment Gateway", account.name)
		self.assertNotEqual(account.get_password("secret_key"), "rk_test_" + "e" * 20)  # the refused change was not stored
		account.secret_key = "rk_test_" + "e" * 20
		account.webhook_signing_secret = self.whsec
		account.save(ignore_permissions=True)
		self.assertEqual(account.get_password("secret_key"), "rk_test_" + "e" * 20)

	def test_secrets_are_encrypted_and_their_changes_logged_without_them(self):
		blob = json.dumps(self.paystack.as_dict(), default=str)
		self.assertNotIn(self.secret, blob)
		self.assertNotIn(self.whsec, blob)
		self.assertEqual(self.paystack.get_password("webhook_signing_secret"), self.whsec)
		new = "whsec_" + frappe.generate_hash(length=24)
		doc = frappe.get_doc("Estate Payment Gateway", self.paystack.name)
		doc.webhook_signing_secret = new
		doc.save(ignore_permissions=True)
		logs = frappe.get_all("Gateway Change Log", filters={"gateway_account": self.paystack.name}, fields=["what", "old_value", "new_value"])
		self.assertIn("Webhook signing secret changed", [l.what for l in logs])
		self.assertNotIn(new, json.dumps(logs))
		self.assertNotIn(self.whsec, json.dumps(logs))

	def test_paystack_defaults_and_its_own_webhook_url(self):
		self.assertEqual([float(self.paystack.get(f)) for f in ("fee_percent", "fee_flat", "fee_flat_waived_below", "fee_cap")], [1.5, 100.0, 2500.0, 2000.0])
		self.assertEqual(int(self.paystack.fee_vat_enabled), 0)
		self.assertTrue(self.paystack.webhook_url.endswith("/api/method/estate_ops.payments.paystack.webhook"))
		self.assertTrue(self.account.webhook_url.endswith("/api/method/estate_ops.payments.squad.webhook"))

	def test_the_fee_schedule_is_checked(self):
		self.paystack.fee_percent = 100
		with self.assertRaises(frappe.ValidationError):
			self.paystack.save(ignore_permissions=True)

	def test_live_mode_is_refused_on_a_paystack_test_account(self):
		with self.assertRaises(frappe.ValidationError):
			self.settings(active_gateway_account=self.paystack.name, payment_mode="Live")
		self.settings(active_gateway_account=self.paystack.name, payment_mode="Demo")

	def test_demo_mode_is_refused_on_a_live_paystack_account(self):
		live = self.make_paystack(environment="live")
		with self.assertRaises(frappe.ValidationError):
			self.settings(active_gateway_account=live.name, payment_mode="Demo")

	def test_the_transfer_window_is_checked_against_the_active_gateway(self):
		self.settings(transfer_session_minutes=600)  # Squad takes up to 1440
		with self.assertRaises(frappe.ValidationError) as caught:
			self.use(self.paystack)
		self.assertIn("15 to 480", str(caught.exception))
		self.settings(transfer_session_minutes=480)
		self.use(self.paystack)
		with self.assertRaises(frappe.ValidationError):
			self.settings(transfer_session_minutes=481)
		with self.assertRaises(frappe.ValidationError):
			self.settings(transfer_session_minutes=14)
		self.settings(transfer_session_minutes=15)
		self.assertEqual(gateway.window_limits("Squad"), (15, 1440))
		self.assertEqual(gateway.window_limits("Paystack"), (15, 480))

	def test_there_is_no_pool_to_top_up_on_paystack(self):
		with self.assertRaises(frappe.ValidationError):
			self.paystack.top_up_pool()
		self.assertFalse(get_adapter(self.paystack).create_pool_account()["ok"])
		self.assertIsNone(get_adapter(self.paystack).query_pool_count())

	def test_the_webhook_outage_simulation_is_squad_only(self):
		self.paystack.simulate_webhook_outage = 1
		with self.assertRaises(frappe.ValidationError):
			self.paystack.save(ignore_permissions=True)

	def test_paystack_has_its_own_clearing_ledger_and_mode_of_payment(self):
		abbr = frappe.db.get_value("Company", self.company, "abbr")
		self.assertEqual([r.clearing_account for r in self.paystack.companies], [f"Paystack Clearing (Test) - {abbr}"])
		self.assertTrue(self.account.companies[0].clearing_account.startswith("Squad Clearing (Sandbox)"))  # (named after its label if an earlier account owns the plain ledger)
		self.assertTrue(frappe.db.exists("Mode of Payment", "Paystack (Test)"))
		live = self.make_paystack(environment="live")
		self.assertEqual([r.clearing_account for r in live.companies], [f"Paystack Clearing - {abbr}"])
		self.assertEqual(accounting.mode_of_payment("live", "Paystack"), "Paystack")
		self.assertEqual(accounting.mode_of_payment("sandbox", "Squad"), "Squad (Sandbox)")


# -- the adapter and the HTTP it makes (patched: never the network) --------------------------------------------------------

def fake_response(status=200, body=None):
	response = MagicMock()
	response.status_code = status
	response.json.return_value = body if body is not None else {}
	return response


class TestPaystackAdapter(PBase):
	def real(self, key=None, environment="sandbox"):
		return get_adapter(self.make_paystack(environment=environment, mock=0, key=key or self.secret))

	def test_a_transfer_session_is_a_post_to_charge_with_kobo_reference_expiry_and_metadata(self):
		adapter = self.real()
		body = {"status": True, "data": {"status": "pending_bank_transfer", "reference": "R1", "account_number": "0123456789", "account_name": "ESTAVO", "bank": {"name": "Test Bank"}, "account_expires_at": "2026-12-10T12:00:00Z"}}
		with patch("estate_ops.payments.paystack.requests.request", return_value=fake_response(200, body)) as call:
			out = adapter.create_transfer_session(101_600, 40 * 60, "KBE-X-20261210120000-abcde", "p@example.com", {"unit": "U1", "purpose": "everything"})
		args, kwargs = call.call_args
		self.assertEqual((args[0], args[1]), ("POST", "https://api.paystack.co/charge"))
		sent = json.loads(kwargs["data"])
		self.assertEqual((sent["amount"], sent["reference"], sent["email"]), (101_600, "KBE-X-20261210120000-abcde", "p@example.com"))
		self.assertEqual(sent["metadata"], {"unit": "U1", "purpose": "everything"})
		self.assertTrue(sent["bank_transfer"]["account_expires_at"].endswith("Z"))
		self.assertEqual(kwargs["headers"]["Authorization"], f"Bearer {self.secret}")
		self.assertEqual(kwargs["timeout"], 30)
		self.assertEqual((out["account_number"], out["account_name"], out["bank"]), ("0123456789", "ESTAVO", "Test Bank"))
		self.assertEqual(adapter.last_raw["data"]["status"], "pending_bank_transfer")

	def test_the_expiry_is_clamped_to_fifteen_minutes_to_eight_hours(self):
		adapter = self.real()
		stamps = []
		for seconds in (60, 40 * 60, 20 * 3600):
			with patch("estate_ops.payments.paystack.requests.request", return_value=fake_response(200, {"status": True, "data": {"account_number": "1"}})) as call:
				adapter.create_transfer_session(1000, seconds, "R", "p@example.com")
			stamps.append(json.loads(call.call_args.kwargs["data"])["bank_transfer"]["account_expires_at"])
		from datetime import datetime, timezone

		deltas = [(datetime.strptime(x, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)).total_seconds() for x in stamps]
		self.assertTrue(14 * 60 < deltas[0] < 16 * 60, deltas)
		self.assertTrue(39 * 60 < deltas[1] < 41 * 60, deltas)
		self.assertTrue(7.9 * 3600 < deltas[2] < 8.1 * 3600, deltas)

	def test_a_401_or_403_says_which_endpoint_the_key_lacks_permission_for(self):
		adapter = self.real()
		for status in (401, 403):
			with patch("estate_ops.payments.paystack.requests.request", return_value=fake_response(status, {"status": False, "message": "Invalid key"})):
				with self.assertRaises(GatewayError) as caught:
					adapter.create_transfer_session(1000, 2400, "R", "p@example.com")
				self.assertIn("key lacks permission for /charge", str(caught.exception))
				with self.assertRaises(GatewayError) as caught:
					adapter.verify_transaction("R")
				self.assertIn("key lacks permission for /transaction/verify/:reference", str(caught.exception))
				with self.assertRaises(GatewayError) as caught:
					adapter.test_connection()
				self.assertIn("key lacks permission for /transaction", str(caught.exception))
		mock = get_adapter(self.paystack)
		paystack.MOCK_ERRORS["/transaction/verify/:reference"] = 403
		with self.assertRaises(GatewayError) as caught:
			mock.verify_transaction("R")
		self.assertIn("key lacks permission for /transaction/verify/:reference", str(caught.exception))

	def test_test_connection_reads_the_transactions_list_not_the_balance(self):
		adapter = self.real()
		with patch("estate_ops.payments.paystack.requests.request", return_value=fake_response(200, {"status": True, "data": []})) as call:
			message = adapter.test_connection()
		self.assertEqual(call.call_args.args[1], "https://api.paystack.co/transaction")
		self.assertEqual(call.call_args.kwargs["params"], {"perPage": 1})
		self.assertIn("OK", message)
		self.assertNotIn("balance", call.call_args.args[1])

	def test_the_environment_comes_from_the_prefix_for_an_sk_key_and_for_an_rk_key_that_shows_one(self):
		with patch("estate_ops.payments.paystack.requests.request", return_value=fake_response(200, {"status": True, "data": [{"domain": "live"}]})):
			self.assertIn("read from the key's prefix", self.real().test_connection())  # the prefix wins; the answer's domain is not consulted
			self.assertIn("read from the key's prefix", self.real(key="rk_test_" + "a" * 20).test_connection())

	def test_an_rk_key_with_a_silent_prefix_gets_its_environment_from_the_response(self):
		key = "rk_" + "f" * 24
		with patch("estate_ops.payments.paystack.requests.request", return_value=fake_response(200, {"status": True, "data": [{"domain": "test"}]})):
			self.assertIn("read from the transaction returned", self.real(key=key).test_connection())
		with patch("estate_ops.payments.paystack.requests.request", return_value=fake_response(200, {"status": True, "data": [{"domain": "live"}]})):
			with self.assertRaises(GatewayError) as caught:
				self.real(key=key).test_connection()  # a sandbox account, but the key's account answers live
			self.assertIn("says live", str(caught.exception))
		with patch("estate_ops.payments.paystack.requests.request", return_value=fake_response(200, {"status": True, "data": []})):
			self.assertIn("could not be read", self.real(key=key).test_connection())  # no transactions yet: say so, never guess

	def test_mock_mode_never_touches_the_network(self):
		with patch("estate_ops.payments.paystack.requests.request") as call:
			out = get_adapter(self.paystack).create_transfer_session(101_600, 2400, "KBE-REF", "p@example.com")
			self.assertIn("Mock", get_adapter(self.paystack).test_connection())
		call.assert_not_called()
		self.assertTrue(out["bank"].startswith("Test Bank"))
		self.assertEqual(out["expected_amount"], "1016.00")

	def test_the_pay_page_shows_the_gateways_own_bank_not_a_hard_coded_one(self):
		self.bill(1, amount=1000)
		self.assertTrue(self.session().dva_bank.startswith("GTBank"))  # the Squad mock's answer
		self.use(self.paystack)
		self.assertTrue(self.session().dva_bank.startswith("Test Bank"))


# -- the webhook -------------------------------------------------------------------------------------------------------

class TestPaystackWebhook(PBase):
	def setUp(self):
		super().setUp()
		self.bill(1, amount=1000)
		self.txn = self.ps_session()

	def test_both_signature_schemes_post_the_payment_once(self):
		(code, detail), _ = self.ps_pay(self.txn, scheme="current")
		self.assertEqual((code, detail), (200, "queued"))
		entry = self.entries(self.txn)
		self.assertEqual(len(entry), 1)
		self.assertEqual(entry[0].mode_of_payment, "Paystack (Test)")  # a test-mode payment says so
		self.assertEqual(frappe.db.get_value("Gateway Transaction", self.txn.name, "status"), "SUCCESS")
		self.bill(2, amount=3000)  # a fresh session for the legacy scheme
		txn = self.session(purpose="custom", amount=1000)
		(code, _), _ = self.ps_pay(txn, scheme="legacy")
		self.assertEqual(code, 200)
		self.assertEqual(len(self.entries(txn)), 1)

	def test_the_event_is_stored_raw_with_the_header_that_verified_it(self):
		(code, _), data = self.ps_pay(self.txn, scheme="both")
		event = frappe.get_all("Gateway Event", filters={"merchant_reference": self.txn.our_ref}, fields=["raw_payload", "signature_header", "event_type", "process_result", "verified", "event_status"], order_by="creation")[0]
		self.assertEqual(event.signature_header, "Paystack-Signature")  # the current scheme is tried first
		self.assertEqual(event.event_type, "charge.success")
		self.assertEqual(json.loads(event.raw_payload)["data"]["reference"], self.txn.our_ref)
		note = frappe.db.get_value("Gateway Event", {"merchant_reference": self.txn.our_ref}, "signature_note")
		self.assertIn("headers received: Paystack-Signature+x-paystack-signature; verified by Paystack-Signature", note)
		self.assertNotIn(self.secret, event.raw_payload)

	def test_a_tampered_body_a_stale_timestamp_and_a_wrong_key_are_all_refused(self):
		before = frappe.db.count("Gateway Event", {"event_status": processing.REJECTED})
		for kw in ({"tamper": True}, {"t": int(time.time()) - 301}, {"t": int(time.time()) + 301}, {"whsec": "whsec_wrong" + "x" * 20, "scheme": "current"}, {"key": "sk_test_wrong" + "x" * 20, "scheme": "legacy"}):
			(code, detail), _ = self.ps_pay(self.txn, **{"scheme": "current", **kw} if "scheme" not in kw else kw)
			self.assertEqual((code, detail), (401, "bad signature"), kw)
		self.assertEqual(self.entries(self.txn), [])
		self.assertEqual(frappe.db.count("Gateway Event", {"event_status": processing.REJECTED}), before + 5)

	def test_an_unsigned_webhook_is_refused_and_recorded(self):
		(code, _), _ = self.ps_pay(self.txn, scheme="none")
		self.assertEqual(code, 401)
		self.assertIn("missing signature", frappe.get_all("Gateway Event", filters={"event_status": processing.REJECTED}, pluck="process_result", order_by="creation desc", limit=1)[0])

	def test_a_stale_timestamp_inside_five_minutes_is_fine(self):
		(code, _), _ = self.ps_pay(self.txn, scheme="current", t=int(time.time()) - 299)
		self.assertEqual(code, 200)

	def test_a_duplicate_delivery_posts_once(self):
		for _ in range(2):
			(code, _), data = self.ps_pay(self.txn)
			self.assertEqual(code, 200)
		self.assertEqual(len(self.entries(self.txn)), 1)
		event = frappe.get_all("Gateway Event", filters={"merchant_reference": self.txn.our_ref, "event_type": "charge.success"}, pluck="name")
		for name in event:  # even the stored events run again: nothing more is posted
			paystack.process_stored_event(name)
		self.assertEqual(len(self.entries(self.txn)), 1)

	def test_the_background_job_is_deduplicated_on_account_reference_and_event(self):
		with patch.dict(frappe.flags, {"in_test": False}), patch("frappe.enqueue") as enqueue:
			self.ps_pay(self.txn)
		kwargs = enqueue.call_args.kwargs
		self.assertEqual(kwargs["job_id"], f"paystack:{self.paystack.name}:{self.txn.our_ref}:charge.success")
		self.assertTrue(kwargs["deduplicate"])
		self.assertEqual(self.entries(self.txn), [])  # answered 200 first; the work was only queued

	def test_the_verify_call_decides_not_the_webhook(self):
		for kw, why in (({"verify_amount": 5}, "amount"), ({"currency": "USD"}, "currency"), ({"status": "failed", "event": "charge.success"}, "status")):
			(code, _), _ = self.ps_pay(self.txn, **kw)
			self.assertEqual(code, 200, why)
			self.assertEqual(self.entries(self.txn), [], why)
		self.assertEqual(frappe.db.get_value("Gateway Transaction", self.txn.name, "status"), "MISMATCH")  # the wrong amount only; the others change nothing

	def test_a_webhook_claiming_the_right_amount_is_not_trusted_when_verify_says_otherwise(self):
		self.ps_pay(self.txn, amount=self.txn.gross_amount, verify_amount=1)
		self.assertEqual(self.entries(self.txn), [])

	def test_a_failed_verify_call_posts_nothing_and_leaves_it_for_the_missed_payment_check(self):
		paystack.MOCK_ERRORS["/transaction/verify/:reference"] = 401
		(code, _), _ = self.ps_pay(self.txn, verify=False)
		self.assertEqual(code, 200)
		self.assertEqual(self.entries(self.txn), [])
		self.assertIn("key lacks permission", frappe.get_all("Gateway Event", filters={"merchant_reference": self.txn.our_ref}, pluck="process_result")[0])

	def test_charge_failed_confirmed_by_verify_marks_it_rejected_with_the_reason(self):
		(code, _), _ = self.ps_pay(self.txn, event="charge.failed", status="failed", reason="Transfer amount did not match")
		self.assertEqual(code, 200)
		row = frappe.db.get_value("Gateway Transaction", self.txn.name, ["status", "gateway_reason", "last_error"], as_dict=True)
		self.assertEqual((row.status, row.gateway_reason), ("MISMATCH", "Transfer amount did not match"))
		history = " ".join(n or "" for n in frappe.get_all("Gateway Status Change", filters={"parent": self.txn.name}, pluck="note"))
		self.assertIn("rejected", history)

	def test_charge_failed_not_confirmed_by_verify_changes_nothing(self):
		(code, _), _ = self.ps_pay(self.txn, event="charge.failed", status="pending")  # verify still says pending
		self.assertEqual(code, 200)
		self.assertEqual(frappe.db.get_value("Gateway Transaction", self.txn.name, "status"), "PENDING")
		self.assertIn("not confirmed", frappe.get_all("Gateway Event", filters={"merchant_reference": self.txn.our_ref}, pluck="process_result")[0])

	def test_bank_transfer_rejected_still_works_if_paystack_sends_it(self):
		(code, _), _ = self.ps_pay(self.txn, event="bank.transfer.rejected", verify=False, reason="Wrong amount sent")
		self.assertEqual(code, 200)
		row = frappe.db.get_value("Gateway Transaction", self.txn.name, ["status", "gateway_reason"], as_dict=True)
		self.assertEqual((row.status, row.gateway_reason), ("MISMATCH", "Wrong amount sent"))

	def test_a_rejected_session_can_still_be_paid_correctly_afterwards(self):
		self.ps_pay(self.txn, event="charge.failed", status="failed")
		self.assertEqual(frappe.db.get_value("Gateway Transaction", self.txn.name, "status"), "MISMATCH")
		self.ps_pay(self.txn)
		self.assertEqual(frappe.db.get_value("Gateway Transaction", self.txn.name, "status"), "SUCCESS")

	def test_refund_events_are_stored_and_answered_200_with_no_action(self):
		(code, detail), _ = self.ps_pay(self.txn, event="refund.processed", verify=False)
		self.assertEqual(code, 200)
		self.assertIn("no action", detail)
		self.assertEqual(self.entries(self.txn), [])
		self.assertEqual(frappe.db.get_value("Gateway Transaction", self.txn.name, "status"), "PENDING")
		self.assertEqual(frappe.db.count("Gateway Event", {"merchant_reference": self.txn.our_ref, "event_type": "refund.processed"}), 1)

	def test_other_events_are_stored_and_ignored(self):
		(code, detail), _ = self.ps_pay(self.txn, event="transfer.success", verify=False)
		self.assertEqual((code, detail), (200, "stored, event type not acted on"))

	def test_an_unknown_reference_is_acknowledged_only_when_the_signature_is_good(self):
		ghost = frappe._dict(our_ref="KBE-GHOST-20261210000000-zzzzz", gross_amount=1000, gateway_account=self.paystack.name)
		(code, detail), _ = self.ps_pay(ghost, verify=False)
		self.assertEqual((code, detail), (200, "unknown reference"))
		(code, _), _ = self.ps_pay(ghost, verify=False, whsec="whsec_nope" + "x" * 20, scheme="current")
		self.assertEqual(code, 401)

	def test_a_restricted_key_account_accepts_only_the_current_scheme(self):
		self.paystack.db_set("enabled", 0)
		restricted = self.make_paystack(key="rk_test_" + "r" * 20)
		self.use(restricted)
		self.bill(2, amount=3000)
		txn = self.session(purpose="custom", amount=1000)
		(code, _), _ = self.ps_pay(txn, scheme="legacy", key="rk_test_" + "r" * 20)
		self.assertEqual(code, 401)  # the legacy scheme is off for a restricted key
		self.assertEqual(self.entries(txn), [])
		(code, _), _ = self.ps_pay(txn, scheme="current")
		self.assertEqual(code, 200)
		self.assertEqual(len(self.entries(txn)), 1)

	def test_a_sk_account_without_a_signing_secret_still_takes_the_legacy_scheme(self):
		plain = self.make_paystack(whsec=None)
		self.use(plain)
		self.bill(2, amount=3000)
		txn = self.session(purpose="custom", amount=1000)
		(code, _), _ = self.ps_pay(txn, scheme="current")
		self.assertEqual(code, 401)  # nothing to verify the current scheme with
		(code, _), _ = self.ps_pay(txn, scheme="legacy")
		self.assertEqual(code, 200)

	def test_the_signature_of_another_gateways_key_does_not_verify(self):
		other = self.make_paystack(key="sk_test_" + frappe.generate_hash(length=24), whsec="whsec_" + frappe.generate_hash(length=24))
		(code, _), _ = self.ps_pay(self.txn, scheme="current", whsec=other.get_password("webhook_signing_secret"))
		self.assertEqual(code, 401)

	def test_a_webhook_from_an_address_not_on_paystacks_list_is_noted_and_only_refused_when_enforced(self):
		(code, _), _ = self.ps_pay(self.txn, ip="203.0.113.9")
		self.assertEqual(code, 200)  # log-only by default
		self.assertIn("not on Paystack's list", frappe.get_all("Gateway Event", filters={"merchant_reference": self.txn.our_ref}, fields=["client_ip", "signature_note"])[0].signature_note)
		self.paystack.enforce_source_ip = 1
		self.paystack.save(ignore_permissions=True)
		self.bill(2, amount=3000)
		txn = self.session(purpose="custom", amount=1000)
		(code, _), _ = self.ps_pay(txn, ip="203.0.113.9")
		self.assertEqual(code, 403)
		(code, _), _ = self.ps_pay(txn, ip=paystack.PAYSTACK_IPS[0])
		self.assertEqual(code, 200)

	def test_the_body_size_and_shape_are_checked(self):
		self.assertEqual(paystack.handle_webhook(b"x" * (paystack.MAX_BODY + 1), {})[0], 413)
		self.assertEqual(paystack.handle_webhook(b"not json", {})[0], 400)
		self.assertEqual(paystack.handle_webhook(b"[1,2]", {})[0], 400)
		self.assertEqual(paystack.handle_webhook(b'{"event": "charge.success"}', {})[0], 400)

	def test_the_real_endpoint_reads_the_raw_body_and_both_headers(self):
		from werkzeug.test import EnvironBuilder
		from werkzeug.wrappers import Request

		paystack.MOCK_VERIFY[self.txn.our_ref] = {"id": 99, "reference": self.txn.our_ref, "amount": kobo(self.txn.gross_amount), "currency": "NGN", "status": "success"}
		raw = json.dumps({"event": "charge.success", "data": {"id": 99, "reference": self.txn.our_ref, "amount": kobo(self.txn.gross_amount), "status": "success"}}).encode()
		frappe.set_user("Guest")
		try:
			builder = EnvironBuilder(method="POST", data=raw, headers={"Paystack-Signature": paystack.sign_current(raw, self.whsec), "Content-Type": "application/json"}, environ_base={"REMOTE_ADDR": paystack.PAYSTACK_IPS[0]})
			frappe.local.request = Request(builder.get_environ())
			frappe.local.request_ip = paystack.PAYSTACK_IPS[0]
			frappe.local.response = frappe._dict()
			out = paystack.webhook()
			self.assertEqual(frappe.local.response.get("http_status_code"), 200)
			self.assertEqual(out["detail"], "queued")
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(len(self.entries(self.txn)), 1)

	def test_a_squad_session_reference_is_never_settled_by_a_paystack_signature(self):
		self.use(self.account)
		self.bill(2, amount=3000)
		squad_txn = self.session(purpose="custom", amount=1000)
		raw = json.dumps({"event": "charge.success", "data": {"reference": squad_txn.our_ref, "amount": kobo(squad_txn.gross_amount)}}).encode()
		frappe.set_user("Guest")
		try:
			code, _ = paystack.handle_webhook(raw, {"current": paystack.sign_current(raw, self.whsec), "legacy": ""})
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(code, 401)
		self.assertEqual(self.entries(squad_txn), [])


# -- the missed-payment check ----------------------------------------------------------------------------------------

class TestPaystackReconcile(PBase):
	def setUp(self):
		super().setUp()
		self.bill(1, amount=1000)
		self.txn = self.ps_session()
		frappe.db.set_value("Gateway Transaction", self.txn.name, "expires_at", add_to_date(now_datetime(), minutes=-30))

	def verify_as(self, status="success", amount=None, currency="NGN", reference=None):
		paystack.MOCK_VERIFY[self.txn.our_ref] = {"id": 8_800_001, "reference": reference or self.txn.our_ref, "amount": kobo(amount if amount is not None else self.txn.gross_amount), "currency": currency, "status": status,
			"authorization": {"sender_name": "LATE PAYER"}}

	def run_check(self):
		with as_gateway():
			jobs._check(self.txn.name)

	def test_a_missed_webhook_is_found_and_posted_under_the_strict_rules(self):
		self.verify_as()
		self.run_check()
		self.assertEqual(len(self.entries(self.txn)), 1)
		self.assertEqual(frappe.db.get_value("Gateway Transaction", self.txn.name, "status"), "SUCCESS")
		self.assertEqual(self.entries(self.txn)[0].mode_of_payment, "Paystack (Test)")

	def test_the_wrong_amount_is_flagged_and_never_posted(self):
		self.verify_as(amount=5)
		self.run_check()
		self.assertEqual(self.entries(self.txn), [])
		self.assertEqual(frappe.db.get_value("Gateway Transaction", self.txn.name, "status"), "NEEDS_REVIEW")

	def test_a_success_in_the_wrong_currency_or_for_another_reference_is_never_posted(self):
		for kw in ({"currency": "USD"}, {"reference": "KBE-OTHER"}):
			self.verify_as(**kw)
			self.run_check()
			self.assertEqual(self.entries(self.txn), [], kw)
			self.assertNotEqual(frappe.db.get_value("Gateway Transaction", self.txn.name, "status"), "SUCCESS")

	def test_an_already_recorded_payment_is_not_posted_again(self):
		self.verify_as()
		self.run_check()
		frappe.db.set_value("Gateway Transaction", self.txn.name, {"status": "PENDING", "payment_entry": None})
		frappe.db.set_value("Payment Entry", self.entries(self.txn)[0].name, "gateway_our_reference", self.txn.our_ref)
		self.run_check()
		self.assertEqual(len(self.entries(self.txn)), 1)

	def test_a_session_that_paystack_shows_unpaid_expires(self):
		self.verify_as(status="abandoned")
		self.run_check()
		self.assertEqual(frappe.db.get_value("Gateway Transaction", self.txn.name, "status"), "EXPIRED")

	def test_an_unreachable_paystack_leaves_the_session_alone(self):
		paystack.MOCK_ERRORS["/transaction/verify/:reference"] = 403
		self.run_check()
		self.assertEqual(frappe.db.get_value("Gateway Transaction", self.txn.name, "status"), "PENDING")


# -- switching between the two payment gateways ---------------------------------------------------------------------

class TestSwitchingPaymentGateways(PBase):
	"""Switch the estate between the Squad Payment Gateway and the Paystack Payment Gateway, back and forth: the active one changes and
	each gateway's own configuration stays exactly as it was, and loads in full every time."""

	def setUp(self):
		super().setUp()
		frappe.db.set_value("Estate Payment Gateway", self.account.name, {"account_name": SQUAD_NAME, "own_fee_schedule": 1, "fee_percent": 1, "fee_cap": 1000, "fee_vat_enabled": 0, "fee_vat_percent": 7.5, "fee_flat": 0, "fee_flat_waived_below": 0, "target_pool_size": 12, "pool_accounts_created": 7})
		self.account.reload()
		self.squad_before, self.paystack_before = gateway.config_for(self.account.name), gateway.config_for(self.paystack.name)

	def assert_both_configs_intact(self, where):
		self.assertEqual(gateway.config_for(self.account.name), self.squad_before, f"{SQUAD_NAME} changed {where}")
		self.assertEqual(gateway.config_for(self.paystack.name), self.paystack_before, f"{PAYSTACK_NAME} changed {where}")

	def test_each_gateway_is_complete_before_any_switch(self):
		squad, ps = self.squad_before, self.paystack_before
		self.assertEqual((squad["label"], squad["provider"], squad["secret_key_set"], squad["webhook_secret_set"]), (SQUAD_NAME, "Squad", True, False))
		self.assertEqual((ps["label"], ps["provider"], ps["secret_key_set"], ps["webhook_secret_set"]), (PAYSTACK_NAME, "Paystack", True, True))
		self.assertEqual(squad["pool"], {"target": 12, "created": 7})
		self.assertIsNone(ps["pool"])
		self.assertEqual(squad["transfer_window_minutes"], (15, 1440))
		self.assertEqual(ps["transfer_window_minutes"], (15, 480))
		self.assertEqual(float(ps["fee_schedule"]["fee_percent"]), 1.5)
		self.assertEqual(float(squad["fee_schedule"]["fee_percent"]), 1.0)
		self.assertNotEqual(squad["webhook_url"], ps["webhook_url"])
		self.assertTrue(squad["clearing_accounts"] and ps["clearing_accounts"])
		self.assertFalse(set(squad["clearing_accounts"]) & set(ps["clearing_accounts"]))  # money never shares a ledger

	def test_switching_to_paystack_and_back_keeps_both_configurations_and_loads_the_right_one(self):
		self.use(self.account)
		self.assertEqual(gateway.active_account(self.company).name, self.account.name)
		self.assertIsInstance(get_adapter(gateway.active_account(self.company)), SquadAdapter)
		squad_quote = sessions.quote(self.company, 10_000)
		self.assertEqual(squad_quote["fee"], fees.to_naira(fees.compute(kobo(10_000), 1, kobo(1000), False)["fee"]))
		self.assert_both_configs_intact("with Squad active")

		for round_ in range(2):  # twice round: nothing is lost on the way back
			self.use(self.paystack)
			active = gateway.active_account(self.company)
			self.assertEqual((active.name, active.provider, active.account_name), (self.paystack.name, "Paystack", PAYSTACK_NAME))
			self.assertIsInstance(get_adapter(active), paystack.PaystackAdapter)
			self.assertEqual(fees.settings_for(self.company)["model"], "paystack")
			self.assertEqual(sessions.quote(self.company, 10_000)["gross"], 10_254.0)  # Paystack's schedule loaded
			self.assertEqual(gateway.window_limits(active.provider), (15, 480))
			self.assert_both_configs_intact(f"after switching to Paystack (round {round_ + 1})")

			self.use(self.account)
			active = gateway.active_account(self.company)
			self.assertEqual((active.name, active.provider, active.account_name), (self.account.name, "Squad", SQUAD_NAME))
			self.assertIsInstance(get_adapter(active), SquadAdapter)
			self.assertNotIn("model", fees.settings_for(self.company))
			self.assertEqual(sessions.quote(self.company, 10_000), squad_quote)  # Squad's schedule loaded again, unchanged
			self.assertEqual(gateway.window_limits(active.provider), (15, 1440))
			self.assert_both_configs_intact(f"after switching back to Squad (round {round_ + 1})")

	def test_the_keys_and_secrets_survive_the_switch_and_still_verify(self):
		self.use(self.paystack)
		self.use(self.account)
		self.assertEqual(frappe.get_doc("Estate Payment Gateway", self.account.name).get_password("secret_key"), self.key)
		ps = frappe.get_doc("Estate Payment Gateway", self.paystack.name)
		self.assertEqual((ps.get_password("secret_key"), ps.get_password("webhook_signing_secret")), (self.secret, self.whsec))
		raw = b'{"event":"charge.success","data":{"reference":"x"}}'
		self.assertEqual(get_adapter(ps).verify_webhook(raw, {"current": paystack.sign_current(raw, self.whsec), "legacy": ""}), "Paystack-Signature")

	def test_every_switch_is_logged_and_the_account_switched_to_gets_its_own_sessions(self):
		self.bill(1, amount=5000)
		self.use(self.paystack)
		ps_txn = self.session()
		self.assertEqual((ps_txn.gateway_account, ps_txn.dva_bank[:9]), (self.paystack.name, "Test Bank"))
		self.use(self.account)
		squad_txn = self.session(purpose="custom", amount=2000)
		self.assertEqual((squad_txn.gateway_account, squad_txn.dva_bank[:6]), (self.account.name, "GTBank"))
		changes = frappe.get_all("Gateway Change Log", filters={"what": "Active gateway account changed"}, fields=["old_value", "new_value"], order_by="creation")
		self.assertIn((self.account.name, self.paystack.name), [(c.old_value, c.new_value) for c in changes])
		self.assertIn((self.paystack.name, self.account.name), [(c.old_value, c.new_value) for c in changes])
		self.assert_both_configs_intact("after sessions on both")

	def test_a_squad_session_pending_at_the_switch_still_posts_after_the_estate_moves_to_paystack(self):
		self.bill(1, amount=1000)
		squad_txn = self.session()
		self.use(self.paystack)
		self.assertEqual(frappe.db.get_value("Gateway Transaction", squad_txn.name, "status"), "PENDING")
		(code, _), _ = self.pay(squad_txn)
		self.assertEqual(code, 200)
		self.assertEqual(frappe.db.get_value("Gateway Transaction", squad_txn.name, "status"), "SUCCESS")
		entry = self.entries(squad_txn)
		self.assertEqual((len(entry), entry[0].mode_of_payment), (1, "Squad (Sandbox)"))  # posted as Squad money, into Squad's ledger
		self.assert_both_configs_intact("after a late Squad payment")

	def test_a_paystack_session_pending_at_the_switch_still_posts_after_the_estate_moves_back_to_squad(self):
		self.bill(1, amount=1000)
		ps_txn = self.ps_session()
		self.use(self.account)
		(code, _), _ = self.ps_pay(ps_txn)
		self.assertEqual(code, 200)
		self.assertEqual(frappe.db.get_value("Gateway Transaction", ps_txn.name, "status"), "SUCCESS")
		self.assertEqual(self.entries(ps_txn)[0].mode_of_payment, "Paystack (Test)")
		self.assert_both_configs_intact("after a late Paystack payment")

	def test_a_disabled_gateway_keeps_its_configuration_and_cannot_be_selected(self):
		self.paystack.enabled = 0
		self.paystack.save(ignore_permissions=True)
		self.paystack_before = gateway.config_for(self.paystack.name)
		self.settings(active_gateway_account=self.paystack.name)  # selectable in Off mode, but takes no payments
		self.assertIsNone(gateway.active_account(self.company))
		with self.assertRaises(frappe.ValidationError):
			self.settings(payment_mode="Demo")
		self.use(self.account)
		self.assert_both_configs_intact("with Paystack disabled")

	def test_the_change_of_the_transfer_window_blocks_the_switch_and_nothing_else_moves(self):
		self.settings(transfer_session_minutes=900)
		with self.assertRaises(frappe.ValidationError):
			self.use(self.paystack)
		self.assertEqual(frappe.db.get_value("Estate Settings", self.company, "active_gateway_account"), self.account.name)  # still Squad
		self.assert_both_configs_intact("after a refused switch")
