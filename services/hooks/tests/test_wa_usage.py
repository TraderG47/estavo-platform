"""WhatsApp usage and its charge (licence wallet spec section 6, 3w-2): counted by estavo-hooks from Meta's priced status events, charged in
arrears from the credit at the rate in force on each message's day, plus the margin, less the monthly allowance."""
import datetime as dt
import sys
import pathlib
import unittest
from decimal import Decimal

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from estate_ops.licensing import core  # noqa: E402
from test_hooks import HooksBase  # noqa: E402
from test_whatsapp import APP_SECRET, wa_block  # noqa: E402

from estavo_hooks import jobs, wa_usage  # noqa: E402


def ts(y, m, d, hh=12):
	return int(dt.datetime(y, m, d, hh, tzinfo=jobs.LAGOS).timestamp())


def status(wamid, when, category="utility", billable=True, kind="delivered", number="1001"):
	"""One status change as Meta sends it, with the pricing."""
	return {"field": "messages", "value": {"messaging_product": "whatsapp", "metadata": {"phone_number_id": number}, "statuses": [
		{"id": wamid, "status": kind, "timestamp": str(when), "recipient_id": "2348000000001",
		 "pricing": {"billable": billable, "pricing_model": "CBP", "category": category}}]}}


class UsageBase(HooksBase):
	"""alpha's number is on Flexsource's WABA (metered); beta holds its own WABA (never metered)."""

	def setUp(self):
		super().setUp()
		for tid, block in (("alpha", wa_block("1001", "flexsource", "9000")), ("beta", wa_block("2002", "estate", "9222"))):
			path = self.tmp / "tenants" / f"{tid}.yaml"
			path.write_text(path.read_text() + block)
		(self.tmp / "secrets/whatsapp_app_secret").write_text(APP_SECRET)

	def post(self, payload, secret=APP_SECRET):
		import hashlib
		import hmac
		import json

		raw = json.dumps(payload).encode()
		sig = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
		return raw, sig, self.public.post("/whatsapp/webhook", data=raw, headers={"X-Hub-Signature-256": sig, "Content-Type": "application/json"})

	TERMS = {**core.default_terms("annual"), "licensed_units": 20, "annual_price": 1_200_000, "term_months": 12}

	def deliver(self, *changes, entry="9000"):
		return self.post({"object": "whatsapp_business_account", "entry": [{"id": entry, "changes": list(changes)}]})

	def rate(self, category, usd, effective="2027-01-01"):
		"""Meta's price per message in US dollars."""
		self.h.ledger.add_platform_setting(f"wa_rate_{category}", '"%s"' % usd, effective, "test", "test rate")

	def fx(self, naira_per_usd="1000", effective="2027-01-01"):
		self.h.ledger.add_platform_setting("usd_ngn_rate", '"%s"' % naira_per_usd, effective, "test", "test exchange rate")

	def annual(self, **terms):
		self.licence("alpha", "alpha.example.com", "2027-12-31", issued="2027-01-01T00:00:00Z", plan="annual", terms={**self.TERMS, **terms})

	def close_month(self, y=2027, m=3, d=2):
		now = dt.datetime(y, m, d, 12, tzinfo=jobs.LAGOS)
		return {c: done for c, e, done in jobs.run_all(self.h, now)}.get("alpha")

	def charges(self):
		return [(e["reference"], e["amount"] / 100, e["reason"]) for e in self.h.ledger.wallet_entries("alpha", "test", 100, "whatsapp")]


class TestCounting(UsageBase):
	def test_a_priced_message_is_counted_once_however_often_meta_repeats_its_price(self):
		for kind in ("sent", "delivered", "read"):
			self.deliver(status("wamid.A", ts(2027, 2, 10), kind=kind))
		self.assertEqual(self.h.ledger.wa_usage_month("alpha", "test", "2027-02"), [{"day": "2027-02-10", "category": "utility", "billable": 1, "n": 1}])

	def test_only_a_tenant_on_flexsources_waba_is_metered(self):
		self.deliver(status("wamid.B", ts(2027, 2, 10), number="2002"), entry="9222")  # beta holds its own WABA and pays Meta itself
		self.assertEqual(self.h.ledger.query("select * from wa_usage"), [])

	def test_a_change_without_a_number_or_without_pricing_counts_nothing(self):
		no_number = status("wamid.C", ts(2027, 2, 10))
		del no_number["value"]["metadata"]
		unpriced = status("wamid.D", ts(2027, 2, 10))
		del unpriced["value"]["statuses"][0]["pricing"]
		self.deliver(no_number, unpriced)
		self.assertEqual(self.h.ledger.query("select * from wa_usage"), [])

	def test_a_free_service_conversation_is_recorded_and_costs_nothing(self):
		self.deliver(status("wamid.E", ts(2027, 2, 10), category="service", billable=False))
		rows = self.h.ledger.wa_usage_month("alpha", "test", "2027-02")
		self.assertEqual([(r["category"], r["billable"]) for r in rows], [("service", 0)])
		priced = wa_usage.price_month(self.h.ledger, "alpha", "test", "2027-02", {}, None)
		self.assertEqual((priced["free"], priced["net"]), (1, Decimal("0.00")))

	def test_the_usage_ledger_cannot_be_edited(self):
		self.deliver(status("wamid.F", ts(2027, 2, 10)))
		for sql in ("update wa_usage set category = 'service'", "delete from wa_usage"):
			with self.assertRaises(Exception):
				self.h.ledger._write(sql, ())


class TestPricing(UsageBase):
	def test_each_message_is_priced_at_the_rate_in_force_on_its_own_day_plus_the_margin(self):
		self.fx("1000")
		self.rate("utility", "0.01", "2027-01-01")
		self.rate("utility", "0.012", "2027-02-15")  # Meta's rate changes in mid-month
		self.deliver(status("w1", ts(2027, 2, 10)), status("w2", ts(2027, 2, 20)), status("w3", ts(2027, 2, 21)))
		priced = wa_usage.price_month(self.h.ledger, "alpha", "test", "2027-02", {"whatsapp_margin_percent": 20}, "flow")
		self.assertEqual(priced["net"], Decimal("40.80"))  # 10 + 12 + 12 = 34 naira at 1000 naira a dollar, plus the 20% margin
		self.assertEqual(priced["rates"], ["USD/NGN 1000 from 2027-01-01", "utility USD 0.01 from 2027-01-01", "utility USD 0.012 from 2027-02-15"])

	def test_the_exchange_rate_in_force_on_each_messages_day_is_used(self):
		self.rate("utility", "0.01")
		self.fx("1000", "2027-01-01")
		self.fx("1500", "2027-02-15")  # the bank's rate moves in mid-month
		self.deliver(status("w1", ts(2027, 2, 10)), status("w2", ts(2027, 2, 20)))
		priced = wa_usage.price_month(self.h.ledger, "alpha", "test", "2027-02", {"whatsapp_margin_percent": 0}, "flow")
		self.assertEqual(priced["net"], Decimal("25.00"))  # 10 + 15
		self.assertIn("USD/NGN 1500 from 2027-02-15", priced["rates"])

	def test_a_month_with_no_exchange_rate_has_no_price_yet(self):
		self.rate("utility", "0.01")
		self.deliver(status("w1", ts(2027, 2, 10)))
		priced = wa_usage.price_month(self.h.ledger, "alpha", "test", "2027-02", {}, "flow")
		self.assertEqual((priced["net"], priced["missing"]), (None, ["usd_ngn_rate"]))

	def test_the_monthly_allowance_is_used_up_oldest_first_and_only_the_rest_is_charged(self):
		self.fx("1000")
		self.rate("utility", "0.01")
		self.deliver(*[status(f"w{i}", ts(2027, 2, 1 + i)) for i in range(5)])
		priced = wa_usage.price_month(self.h.ledger, "alpha", "test", "2027-02", {"whatsapp_allowance_per_month": 3, "whatsapp_margin_percent": 0}, "annual")
		self.assertEqual((priced["allowance_used"], priced["net"]), (3, Decimal("20.00")))

	def test_an_annual_licence_gets_500_free_messages_by_default_and_others_none(self):
		self.fx("1000")
		self.rate("utility", "0.01")
		self.deliver(status("w1", ts(2027, 2, 10)))
		self.assertEqual(wa_usage.price_month(self.h.ledger, "alpha", "test", "2027-02", {}, "annual")["net"], Decimal("0.00"))
		self.assertEqual(wa_usage.price_month(self.h.ledger, "alpha", "test", "2027-02", {}, "flow")["net"], Decimal("12.00"))  # 10 plus the default 20%

	def test_a_category_with_no_rate_has_no_price_yet(self):
		self.fx("1000")
		self.deliver(status("w1", ts(2027, 2, 10), category="marketing"))
		priced = wa_usage.price_month(self.h.ledger, "alpha", "test", "2027-02", {}, "flow")
		self.assertEqual((priced["net"], priced["missing"]), (None, ["marketing"]))


class TestTheMonthlyCharge(UsageBase):
	def test_a_closed_month_is_charged_once_in_arrears_and_names_its_rates(self):
		self.annual(whatsapp_allowance_per_month=1, whatsapp_margin_percent=10)
		self.fx("1000")
		self.rate("utility", "0.01")
		self.deliver(status("w1", ts(2027, 2, 3)), status("w2", ts(2027, 2, 4)), status("w3", ts(2027, 2, 5)))
		done = self.close_month()
		self.assertEqual(done["whatsapp"], [("2027-02", 22.0)])  # 2 messages after the allowance, 10 each, plus 10%
		self.close_month()
		self.close_month(d=3)
		lines = self.charges()
		self.assertEqual([(r, a) for r, a, _ in lines], [("2027-02", 22.0)])  # once, however often the job runs
		self.assertIn("utility USD 0.01 from 2027-01-01", lines[0][2])  # the statement line shows the rates used
		self.assertIn("USD/NGN 1000 from 2027-01-01", lines[0][2])
		self.assertIn("3 utility", lines[0][2])

	def test_a_missing_rate_holds_the_month_with_one_alert_and_the_charge_follows_when_it_is_set(self):
		self.annual(whatsapp_allowance_per_month=0, whatsapp_margin_percent=0)
		self.fx("1000")
		self.deliver(status("w1", ts(2027, 2, 3), category="marketing"))
		self.close_month()
		self.close_month(d=3)
		self.assertEqual(self.charges(), [])
		alerts = [a for a in self.h.ledger.query("select kind, reference from alerts") if a["kind"] == "wa_rate_missing"]
		self.assertEqual(len(alerts), 1)
		self.rate("marketing", "0.03")
		self.close_month(d=4)
		self.assertEqual([(r, a) for r, a, _ in self.charges()], [("2027-02", 30.0)])

	def test_a_missing_exchange_rate_holds_the_month_with_one_alert_too(self):
		self.annual(whatsapp_allowance_per_month=0, whatsapp_margin_percent=0)
		self.rate("utility", "0.01")
		self.deliver(status("w1", ts(2027, 2, 3)))
		self.close_month()
		self.close_month(d=3)
		self.assertEqual(self.charges(), [])
		self.assertEqual(len([a for a in self.h.ledger.query("select kind from alerts") if a["kind"] == "wa_rate_missing"]), 1)
		self.fx("1000")
		self.close_month(d=4)
		self.assertEqual([(r, a) for r, a, _ in self.charges()], [("2027-02", 10.0)])

	def test_a_month_with_only_free_messages_posts_nothing(self):
		self.annual()
		self.deliver(status("w1", ts(2027, 2, 3), category="service", billable=False))
		self.close_month()
		self.assertEqual(self.charges(), [])


class TestTheRateTable(UsageBase):
	def cli(self, *argv):
		from estavo_hooks import cli
		return cli.run(self.h, list(argv), by="gabriel")

	def test_a_rate_is_set_like_any_platform_setting_with_a_date_and_a_reason(self):
		out = self.cli("platform-setting", "wa_rate_utility", "0.0112", "--effective", "2027-03-01", "--reason", "Meta's new price list")
		self.assertEqual((out["key"], out["value"], out["effective_from"]), ("wa_rate_utility", "0.0112", "2027-03-01"))
		self.assertEqual(wa_usage.rate_on(self.h.ledger, "utility", "2027-03-15"), (Decimal("0.0112"), "2027-03-01"))
		self.assertIsNone(wa_usage.rate_on(self.h.ledger, "utility", "2027-02-28"))  # nothing before its date

	def test_a_bad_price_is_refused(self):
		for bad in ("-1", "abc", "5000"):
			with self.subTest(bad=bad), self.assertRaises(SystemExit):
				self.cli("platform-setting", "wa_rate_utility", bad, "--reason", "x")

	def test_the_exchange_rate_is_a_dated_setting_above_zero(self):
		out = self.cli("platform-setting", "usd_ngn_rate", "1650", "--effective", "2027-03-01", "--reason", "the rate the bank charged on Meta's last payment")
		self.assertEqual((out["key"], out["value"]), ("usd_ngn_rate", "1650"))
		self.assertEqual(wa_usage.fx_on(self.h.ledger, "2027-03-15"), (Decimal("1650"), "2027-03-01"))
		self.assertIsNone(wa_usage.fx_on(self.h.ledger, "2027-02-28"))
		for bad in ("0", "-5", "abc"):
			with self.subTest(bad=bad), self.assertRaises(SystemExit):
				self.cli("platform-setting", "usd_ngn_rate", bad, "--reason", "x")

	def test_the_usage_command_shows_what_a_month_costs_without_posting_it(self):
		self.annual(whatsapp_allowance_per_month=0, whatsapp_margin_percent=0)
		self.fx("1000")
		self.rate("utility", "0.01")
		self.deliver(status("w1", ts(2027, 2, 3)))
		out = self.cli("wa-usage", "alpha", "2027-02")
		self.assertEqual((out["counts"], out["net"]), ({"utility": 1}, "10.00"))
		self.assertEqual(self.charges(), [])


if __name__ == "__main__":
	unittest.main()
