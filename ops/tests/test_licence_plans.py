"""Licence plans (spec-licence-wallet section 0): the signed plan and terms, their validation, the maintenance date as an expiry, and
the issuing command's rules. Licences from before plans keep working."""
import datetime as dt
import pathlib
import sys
import types
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
import license as lic  # noqa: E402
import registry  # noqa: E402
from estate_ops.licensing import core  # noqa: E402

KEY = Ed25519PrivateKey.generate()
TENANT = {"id": "lagoon", "site_name": "lagoon.example.com", "short_code": "LAG", "staging": False}
START = dt.date(2027, 1, 4)


def payload(plan=None, terms=None, mode="perpetual", expiry=None, start=START):
	expiry = dt.date.fromisoformat(expiry) if isinstance(expiry, str) else expiry
	return lic.build(TENANT, mode=mode, start=start, expiry=expiry, grace_weeks=2, kid="k", issuer="t", plan=plan, terms=terms)


class TestTerms(unittest.TestCase):
	def test_defaults_cover_what_was_decided_on_23_dec(self):
		annual, own, flow = core.default_terms("annual"), core.default_terms("perpetual", START), core.default_terms("flow")
		self.assertEqual((annual["term_months"], annual["renewal_invoice_days"], annual["whatsapp_allowance_per_month"]), (12, 30, 500))
		self.assertEqual((own["licence_fee"], own["annual_maintenance"]), (500_000, 250_000))
		self.assertEqual(own["maintenance_paid_until"], "2028-01-03")  # the first year is part of the one-off fee
		self.assertEqual((flow["prepay_months_at_onboarding"], flow["wallet_grace_days"], flow["billable_unit_rule"]), (2, 7, "occupied_with_floor"))
		self.assertNotIn("licensed_units", flow)  # the Master must give it

	def test_licensed_units_is_required_and_the_ranges_hold(self):
		t = core.default_terms("flow")
		with self.assertRaisesRegex(core.LicenceInvalid, "needs licensed_units"):
			core.validate_terms("flow", t)
		t["licensed_units"] = 20
		core.validate_terms("flow", t)
		for name, bad in (("licensed_units", 0), ("licensed_units", 2.5), ("sweep_cap_percent", 11), ("vat_percent", -1), ("unit_price", "free"),
		                  ("billing_basis", "per_head"), ("prepay_months_at_onboarding", True)):
			with self.subTest(name=name, bad=bad), self.assertRaises(core.LicenceInvalid):
				core.validate_terms("flow", {**t, name: bad})

	def test_unknown_terms_and_other_plans_terms_are_refused(self):
		t = {**core.default_terms("flow"), "licensed_units": 5}
		with self.assertRaisesRegex(core.LicenceInvalid, "does not have"):
			core.validate_terms("flow", {**t, "licence_fee": 1})
		with self.assertRaisesRegex(core.LicenceInvalid, "does not have"):
			core.validate_terms("annual", {**core.default_terms("annual"), "licensed_units": 5, "unit_price": 1})

	def test_the_basis_needs_its_own_price(self):
		t = {**core.default_terms("flow"), "licensed_units": 5}
		with self.assertRaisesRegex(core.LicenceInvalid, "unit_price"):
			core.validate_terms("flow", {**t, "unit_price": 0})
		with self.assertRaisesRegex(core.LicenceInvalid, "rent_fee_percent"):
			core.validate_terms("flow", {**t, "billing_basis": "percent_of_rent"})
		core.validate_terms("flow", {**t, "billing_basis": "percent_of_rent", "rent_fee_percent": 4})
		with self.assertRaisesRegex(core.LicenceInvalid, "flat_monthly_charge"):
			core.validate_terms("flow", {**t, "billing_basis": "flat"})
		with self.assertRaisesRegex(core.LicenceInvalid, "no sweep"):
			core.validate_terms("flow", {**t, "billing_basis": "flat", "flat_monthly_charge": 90000})
		core.validate_terms("flow", {**t, "billing_basis": "flat", "flat_monthly_charge": 90000, "sweep_cap_percent": 0})


class TestSignedLicences(unittest.TestCase):
	def sign(self, plan, mode, expiry=None, **over):
		terms = {**core.default_terms(plan, START), "licensed_units": 20, **over}
		return core.sign(payload(plan, terms, mode=mode, expiry=expiry), KEY)

	def test_each_plan_signs_and_verifies(self):
		keys = {"k": core.public_key_b64(KEY)}
		for plan, mode, expiry in (("flow", "perpetual", None), ("annual", "term", core.add_months(START, 12).isoformat()), ("perpetual", "perpetual", None)):
			with self.subTest(plan=plan):
				doc = self.sign(plan, mode, expiry)
				got = core.verify(doc, keys, site="lagoon.example.com")
				self.assertEqual((core.plan_of(got), got["terms"]["licensed_units"]), (plan, 20))

	def test_the_plan_decides_the_schedule(self):
		with self.assertRaisesRegex(core.LicenceInvalid, "runs on mode"):
			core.sign(payload("flow", {**core.default_terms("flow"), "licensed_units": 5}, mode="term", expiry="2027-12-31"), KEY)
		with self.assertRaisesRegex(core.LicenceInvalid, "exactly term_months"):
			core.sign(payload("annual", {**core.default_terms("annual"), "licensed_units": 5}, mode="term", expiry="2027-12-31"), KEY)

	def test_a_plan_and_its_terms_go_together_and_are_signed(self):
		p = payload()
		p["plan"] = "flow"
		with self.assertRaisesRegex(core.LicenceInvalid, "go together"):
			core.validate_payload(p)
		doc = self.sign("flow", "perpetual")
		doc["payload"]["terms"]["unit_price"] = 1  # edited
		with self.assertRaises(core.LicenceInvalid):
			core.verify(doc, {"k": core.public_key_b64(KEY)}, site="lagoon.example.com")

	def test_a_licence_from_before_plans_still_works(self):
		doc = core.sign(payload(mode="perpetual"), KEY)
		got = core.verify(doc, {"k": core.public_key_b64(KEY)}, site="lagoon.example.com")
		state = core.evaluate(got, today=START)
		self.assertEqual((state.status, state.plan), ("active", None))

	def test_flow_has_no_expiry(self):
		doc = self.sign("flow", "perpetual")
		self.assertEqual(core.evaluate(doc["payload"], today=START + dt.timedelta(days=4000)).status, "active")

	def test_own_maintenance_runs_on_the_expiry_schedule(self):
		doc = self.sign("perpetual", "perpetual")  # paid until 2028-01-03, grace 2 weeks
		p = doc["payload"]
		due = dt.date(2028, 1, 3)
		cases = {due - dt.timedelta(days=60): "active", due - dt.timedelta(days=20): "warning", due - dt.timedelta(days=3): "cutoff",
		         due + dt.timedelta(days=5): "grace", due + dt.timedelta(days=14): "grace", due + dt.timedelta(days=15): "hold"}
		for today, status in cases.items():
			with self.subTest(today=today):
				self.assertEqual(core.evaluate(p, today=today).status, status)
		paid = self.sign("perpetual", "perpetual", maintenance_paid_until="2029-01-03")["payload"]  # maintenance paid again
		self.assertEqual(core.evaluate(paid, today=due + dt.timedelta(days=20)).status, "active")

	def test_annual_expires_like_a_term(self):
		doc = self.sign("annual", "term", core.add_months(START, 12).isoformat())
		state = core.evaluate(doc["payload"], today=dt.date(2027, 12, 30))
		self.assertEqual((state.status, state.plan, state.expiry), ("cutoff", "annual", dt.date(2028, 1, 3)))


class TestCreditOverlay(unittest.TestCase):
	"""core.apply_credit: awaiting prepayment, grace and hold from the credit; the status itself is never touched."""
	TODAY = dt.date(2027, 3, 10)

	def state(self, plan="flow"):
		terms = {**core.default_terms(plan, START), "licensed_units": 20}
		mode = core.PLAN_MODE[plan]
		expiry = core.add_months(START, 12).isoformat() if plan == "annual" else None
		p = payload(plan, terms, mode=mode, expiry=expiry)
		return p, core.evaluate(p, today=self.TODAY)

	def apply(self, snap, plan="flow", today=None):
		p, st = self.state(plan)
		return core.apply_credit(st, p, snap, today or self.TODAY), st

	def test_without_an_answer_from_hooks_nothing_changes(self):
		for snap in (None, {}):
			out, st = self.apply(snap)
			self.assertEqual(out, st)

	def test_a_positive_or_zero_credit_changes_nothing(self):
		for balance in (500.0, 0.0):
			out, st = self.apply({"activated": True, "balance": balance, "negative_since": None})
			self.assertEqual((out, out.credit), (st, None))

	def test_a_flow_licence_waits_for_its_prepayment_and_other_plans_do_not(self):
		out, st = self.apply({"activated": False, "balance": 0.0, "negative_since": None})
		self.assertEqual((out.credit, out.status, out.payments_open), ("awaiting_prepayment", st.status, True))
		for plan in ("annual", "perpetual"):
			out, st = self.apply({"activated": True, "balance": 0.0, "negative_since": None}, plan)
			self.assertIsNone(out.credit)

	def test_a_negative_credit_is_grace_for_seven_days_then_hold(self):
		snap = {"activated": True, "balance": -2000.0, "negative_since": "2027-03-04"}
		for today, expected in ((dt.date(2027, 3, 4), "grace"), (dt.date(2027, 3, 11), "grace"), (dt.date(2027, 3, 12), "hold"), (dt.date(2027, 6, 1), "hold")):
			with self.subTest(today=today):
				out, st = self.apply(snap, today=today)
				self.assertEqual((out.credit, out.credit_since, out.credit_until), (expected, dt.date(2027, 3, 4), dt.date(2027, 3, 11)))
				self.assertEqual((out.status, out.on_hold, out.payments_open), (st.status, False, True))  # staff tools only: residents keep paying

	def test_the_grace_follows_the_licences_own_days(self):
		p, st = self.state()
		p["terms"]["wallet_grace_days"] = 3
		out = core.apply_credit(st, p, {"activated": True, "balance": -1.0, "negative_since": "2027-03-08"}, self.TODAY)
		self.assertEqual((out.credit, out.credit_until), ("grace", dt.date(2027, 3, 11)))
		self.assertEqual(core.apply_credit(st, p, {"activated": True, "balance": -1.0, "negative_since": "2027-03-08"}, dt.date(2027, 3, 12)).credit, "hold")

	def test_it_applies_to_annual_and_own_for_metered_costs_and_ends_when_topped_up(self):
		snap = {"activated": True, "balance": -50.0, "negative_since": "2027-03-01"}
		for plan in ("annual", "perpetual"):
			self.assertEqual(self.apply(snap, plan)[0].credit, "hold")
		self.assertIsNone(self.apply({"activated": True, "balance": 10.0, "negative_since": None})[0].credit)  # the sweep or a top-up ended it

	def test_an_invalid_or_old_licence_is_left_alone(self):
		p, st = self.state()
		self.assertEqual(core.apply_credit(core.evaluate(None, today=self.TODAY), p, {"activated": False}, self.TODAY).credit, None)
		old = payload(mode="perpetual")
		self.assertIsNone(core.apply_credit(core.evaluate(old, today=self.TODAY), old, {"activated": False, "balance": -5, "negative_since": "2027-03-01"}, self.TODAY).credit)


class TestIssuing(unittest.TestCase):
	def args(self, **kw):
		base = dict(tenant="lagoon", kid=None, issuer="t", grace_weeks=2, method="company", confirm=True, requested_by="Gabriel", years=None,
		            mode=None, plan="annual", licensed_units=20, term=None, months=None, start="2027-01-04")
		base.update(kw)
		return types.SimpleNamespace(**base)

	def run_issue(self, tenant=TENANT, **kw):
		saved = {}
		with patch.object(lic, "tenant", return_value=tenant), patch.object(lic, "load_key", return_value=("k", KEY)), \
				patch.object(lic, "site_today", return_value=dt.date(2027, 1, 10)), patch.object(lic, "install", return_value=True), \
				patch.object(lic, "save_and_log", side_effect=lambda t, doc, **k: saved.update(doc=doc, **k)), patch("sys.stderr"):
			lic.issue(self.args(**kw))
		return saved["doc"]["payload"]

	def test_a_customer_plan_licence_needs_the_clients_approval_first(self):
		with patch.object(lic, "load_key") as load_key, self.assertRaises(SystemExit) as cm:
			self.run_issue()
		self.assertEqual(cm.exception.code, 2)
		load_key.assert_not_called()  # refused before the key is opened
		approved = {**TENANT, "billing_approval": {"approver": "Chair", "date": "2027-01-02", "document": "AGM minute 7"}}
		with self.assertRaises(SystemExit):  # approved, but no price given: never signed with a placeholder
			self.run_issue(approved)
		self.assertEqual(self.run_issue(approved, term=["annual_price=1200000"])["plan"], "annual")

	def test_staging_needs_no_approval(self):
		self.assertEqual(self.run_issue({**TENANT, "staging": True})["plan"], "annual")

	def test_annual_terms_and_the_discount_follow_the_months(self):
		staging = {**TENANT, "staging": True}
		p12 = self.run_issue(staging)
		p24 = self.run_issue(staging, term=["term_months=24"])
		self.assertEqual((p12["terms"]["prepay_discount_percent"], p12["expiry"]), (10, "2028-01-03"))
		self.assertEqual((p24["terms"]["prepay_discount_percent"], p24["expiry"]), (15, "2029-01-03"))
		self.assertEqual(self.run_issue(staging, term=["term_months=24", "prepay_discount_percent=12"])["terms"]["prepay_discount_percent"], 12)
		self.assertEqual((p12["mode"], p12["terms"]["whatsapp_allowance_per_month"]), ("term", 500))

	def test_own_and_flow_modes_and_the_masters_terms(self):
		staging = {**TENANT, "staging": True}
		own = self.run_issue(staging, plan="perpetual", term=["annual_maintenance=300000"])
		self.assertEqual((own["mode"], own["expiry"], own["terms"]["licence_fee"], own["terms"]["annual_maintenance"]), ("perpetual", None, 500000, 300000))
		flow = self.run_issue(staging, plan="flow", term=["unit_price=1500", "sweep_cap_percent=2.5"])
		self.assertEqual((flow["mode"], flow["terms"]["unit_price"], flow["terms"]["sweep_cap_percent"], flow["terms"]["licensed_units"]), ("perpetual", 1500, 2.5, 20))

	def test_a_bad_term_or_a_missing_count_is_refused(self):
		staging = {**TENANT, "staging": True}
		for kw in ({"term": ["vat_percent=900"], "plan": "flow"}, {"licensed_units": None}, {"term": ["nonsense=1"]}, {"term": ["no-equals"]}):
			with self.subTest(kw=kw), self.assertRaises(SystemExit):
				self.run_issue(staging, **kw)

	def test_plan_and_mode_must_agree_and_one_is_needed(self):
		staging = {**TENANT, "staging": True}
		for kw in ({"mode": "term", "plan": "flow"}, {"plan": None, "mode": None}):
			with self.subTest(kw=kw), self.assertRaises(SystemExit):
				self.run_issue(staging, **kw)

	def test_the_registry_accepts_the_approval_and_the_new_log_keys(self):
		self.assertEqual(registry._check_billing_approval({"approver": "Chair", "date": "2027-01-02", "document": "AGM minute 7"}), [])
		for bad in ({"approver": "Chair"}, {"approver": "A", "date": "soon", "document": "d"}, {"approver": " ", "date": "2027-01-02", "document": "d"}):
			self.assertTrue(registry._check_billing_approval(bad))
		entry = {k: "x" for k in registry.LICENCE_KEYS}
		entry.update(sha256="sha256:" + "0" * 64, plan="flow", licensed_units=20)
		self.assertEqual(registry._check_licences([entry]), [])


if __name__ == "__main__":
	unittest.main()
