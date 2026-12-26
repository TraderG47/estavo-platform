"""ops/license.py renew-paid (Gabriel, 24 Dec): a paid Annual renewal or Own maintenance invoice renews the licence by itself, for tenants that
opted in with `licence_auto_renew`. What the new licence says is decided by plan_renewal, which signs nothing."""
import datetime as dt
import json
import pathlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
import license as lic  # noqa: E402
import registry  # noqa: E402
from estate_ops.licensing import core  # noqa: E402

ANNUAL = {**core.default_terms("annual"), "licensed_units": 20, "annual_price": 1_200_000, "term_months": 12}
OWN = {**core.default_terms("perpetual"), "licensed_units": 20, "maintenance_paid_until": "2027-12-31"}


def current(plan, terms, **extra):
	return {"plan": plan, "terms": terms, "start": "2027-01-01", "expiry": "2027-12-31" if plan == "annual" else None, "grace_weeks": 2, **extra}


def request(kind, covers_from="2028-01-01", covers_to="2028-12-31"):
	return {"number": "FLX-2027-000001", "client": "lagoon", "environment": "test", "kind": kind, "covers_from": covers_from, "covers_to": covers_to,
	        "receipt_number": "RCT-2028-000001"}


class TestPlanRenewal(unittest.TestCase):
	def test_annual_waits_for_the_day_the_paid_term_begins_then_a_new_term_starts_on_it(self):
		cur = current("annual", ANNUAL)
		self.assertIsNone(lic.plan_renewal(cur, request("renewal"), dt.date(2027, 12, 20)))  # paid early: a licence cannot start in the future
		plan = lic.plan_renewal(cur, request("renewal"), dt.date(2028, 1, 1))
		self.assertEqual((plan["mode"], plan["start"], plan["expiry"]), ("term", dt.date(2028, 1, 1), dt.date(2028, 12, 31)))
		self.assertEqual(plan["terms"], ANNUAL)

	def test_a_24_month_term_renews_for_24_months(self):
		cur = current("annual", {**ANNUAL, "term_months": 24})
		plan = lic.plan_renewal(cur, request("renewal"), dt.date(2028, 1, 1))
		self.assertEqual(plan["expiry"], dt.date(2029, 12, 31))

	def test_own_moves_the_maintenance_date_at_once_and_keeps_everything_else(self):
		plan = lic.plan_renewal(current("perpetual", OWN), request("maintenance"), dt.date(2027, 12, 5))
		self.assertEqual((plan["mode"], plan["expiry"], plan["terms"]["maintenance_paid_until"]), ("perpetual", None, "2028-12-31"))
		self.assertEqual(plan["terms"]["licence_fee"], OWN["licence_fee"])

	def test_an_invoice_that_does_not_match_the_licence_is_refused(self):
		with self.assertRaises(core.LicenceInvalid):
			lic.plan_renewal(current("annual", ANNUAL), request("maintenance"), dt.date(2028, 1, 1))


class TestRenewPaid(unittest.TestCase):
	install_kwargs = {"return_value": True}
	confirmation_fails = False
	TENANT = {"id": "lagoon", "display_name": "Lagoon", "site_name": "lagoon.example.com", "short_code": "LAG", "bench": "billing-main", "staging": False}

	def run_command(self, tenant, waiting, dry=False, **cur):
		calls = []

		class Hooks:
			@staticmethod
			def hooks_cli(*args):
				calls.append(args)
				return json.dumps(waiting) if args[0] == "renewals-due" else "{}"

			@staticmethod
			def bench_execute(site, method, kwargs):
				calls.append(("bench", site, method, kwargs))
				if self.confirmation_fails:
					raise SystemExit("the site did not answer")
				return ""

		out = []
		with patch.dict(sys.modules, {"tenant": Hooks}), patch.object(registry, "load", return_value={"lagoon": tenant}), \
				patch.object(lic, "newest_licence", return_value=current("annual", ANNUAL)), patch.object(lic, "site_today", return_value=dt.date(2028, 1, 1)), \
				patch.object(lic, "load_key", return_value=("k", object())) as key, patch.object(core, "sign", side_effect=lambda p, k: {"payload": p, "sig": "x"}), \
				patch.object(lic, "install", **self.install_kwargs), patch.object(lic, "save_and_log") as saved, patch.object(lic, "alert_ops") as alert, patch.object(lic, "failure_once") as failed, patch("builtins.print", side_effect=lambda *a: out.append(" ".join(map(str, a)))):
			lic.renew_paid(type("A", (), {"dry_run": dry})())
		self.alert, self.failed = alert, failed
		return calls, saved, key, out

	def test_only_a_tenant_that_opted_in_is_renewed(self):
		calls, saved, key, out = self.run_command(self.TENANT, [request("renewal")])
		saved.assert_not_called()
		key.assert_not_called()  # the signing key is not even opened
		self.assertTrue(any("renew it by hand" in line for line in out))

	def test_an_opted_in_tenant_is_renewed_logged_with_the_invoice_and_marked_done(self):
		calls, saved, key, out = self.run_command({**self.TENANT, "licence_auto_renew": True}, [request("renewal")])
		saved.assert_called_once()
		self.assertIn("FLX-2027-000001", saved.call_args.kwargs["requested_by"])
		order = [c[0] for c in calls]
		self.assertLess(order.index("renewal-done"), order.index("bench"))  # marked done first, then the client is told
		self.assertIn(("renewal-done", "FLX-2027-000001"), [c[:2] for c in calls])
		subject, body = self.alert.call_args.args
		self.assertEqual(subject, "ESTAVO licence renewed: Lagoon")
		for text in ("Client: Lagoon (lagoon)", "Plan: annual", "Old term: 2027-01-01 to 2027-12-31", "New term: 2028-01-01 to 2028-12-31", "Invoice: FLX-2027-000001"):
			self.assertIn(text, body)
		self.failed.assert_not_called()

	def test_the_client_is_told_through_its_own_site_with_the_invoice_and_receipt(self):
		calls, saved, key, out = self.run_command({**self.TENANT, "licence_auto_renew": True}, [request("renewal")])
		told = [c for c in calls if c[0] == "bench"]
		self.assertEqual(len(told), 1)
		_, site, method, kwargs = told[0]
		self.assertEqual((site, method), ("lagoon.example.com", "estate_ops.licensing.credit.send_renewal_confirmation"))
		self.assertEqual((kwargs["kind"], kwargs["until"], kwargs["invoice"], kwargs["receipt"]), ("annual", "2028-12-31", "FLX-2027-000001", "RCT-2028-000001"))

	def test_a_failed_confirmation_is_told_to_flexsource_and_never_undoes_the_renewal(self):
		self.confirmation_fails = True
		calls, saved, key, out = self.run_command({**self.TENANT, "licence_auto_renew": True}, [request("renewal")])
		saved.assert_called_once()
		self.assertIn(("renewal-done", "FLX-2027-000001"), [c[:2] for c in calls])
		self.failed.assert_called_once()
		self.assertIn("confirmation", self.failed.call_args.args[2])
		self.alert.assert_called_once()  # Flexsource is still told of the renewal itself

	def test_a_failure_alerts_once_and_is_tried_again_by_the_next_run(self):
		tenant = {**self.TENANT, "licence_auto_renew": True}
		self.install_kwargs = {"side_effect": SystemExit("bench failed")}
		calls, saved, key, out = self.run_command(tenant, [request("renewal")])
		self.failed.assert_called_once()
		self.assertIn("FLX-2027-000001", self.failed.call_args.args[1])
		self.assertNotIn(("renewal-done", "FLX-2027-000001"), [c[:2] for c in calls])  # not marked done: the next run tries again
		self.alert.assert_not_called()  # no "renewed" e-mail for what did not happen

	def test_a_dry_run_signs_nothing(self):
		calls, saved, key, out = self.run_command({**self.TENANT, "licence_auto_renew": True}, [request("renewal")], dry=True)
		saved.assert_not_called()
		key.assert_not_called()
		self.assertTrue(any("would renew" in line for line in out))

	def test_the_registry_accepts_the_flag(self):
		self.assertIn("licence_auto_renew", registry.SCHEMA)


if __name__ == "__main__":
	unittest.main()
