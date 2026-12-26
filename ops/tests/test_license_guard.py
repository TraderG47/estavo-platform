"""ops/license.py: a customer tenant is licensed only with --confirm and --requested-by; staging needs neither.
The guard runs before the signing key is opened."""
import pathlib
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import license as lic  # noqa: E402


def args(**kw):
	base = dict(confirm=False, requested_by=None)
	base.update(kw)
	return types.SimpleNamespace(**base)


class Guard(unittest.TestCase):
	def test_staging_needs_no_confirmation(self):
		a = args()
		lic.guard({"id": "demo-estate", "staging": True}, a, "issue")
		self.assertEqual(a.requested_by, "staging (automatic)")

	def test_customer_tenant_is_refused_without_confirm_and_requester(self):
		for a in (args(), args(confirm=True), args(requested_by="Gabriel")):
			with self.subTest(a=a), self.assertRaises(SystemExit) as cm, patch("sys.stderr"):
				lic.guard({"id": "lagoon-court", "staging": False}, a, "issue")
			self.assertEqual(cm.exception.code, 2)

	def test_customer_tenant_with_confirm_and_requester(self):
		a = args(confirm=True, requested_by="Gabriel")
		lic.guard({"id": "lagoon-court", "staging": False}, a, "renew")
		self.assertEqual(a.requested_by, "Gabriel")

	def test_refused_before_the_key_is_opened(self):
		with patch.object(lic, "tenant", return_value={"id": "lagoon-court", "staging": False}), \
				patch.object(lic, "load_key") as load_key, patch("sys.stderr"), self.assertRaises(SystemExit):
			lic.issue(args(tenant="lagoon-court", kid=None))
		load_key.assert_not_called()


CUSTOMER = {"id": "lagoon-court", "staging": False, "company": {"time_zone": "Africa/Lagos"}, "billing_approval": {"approver": "A", "date": "2026-12-01", "document": "order form"}}


class PricedForACustomer(unittest.TestCase):
	"""A real client's licence never carries a placeholder or zero price: every price term of the plan is given with --term."""

	def check(self, plan, given, tenant=CUSTOMER):
		return lic.require_priced(tenant, plan, given, lic.plan_terms(plan, {}, None, __import__("datetime").date(2026, 12, 26)))

	def refused(self, plan, given, *names):
		with self.assertRaises(SystemExit) as cm, patch("sys.stderr") as err:
			self.check(plan, given)
		self.assertEqual(cm.exception.code, 2)
		text = "".join(c.args[0] for c in err.write.call_args_list)
		for n in names:
			self.assertIn(n, text)

	def test_each_plan_needs_its_price_terms(self):
		self.refused("flow", {}, "unit_price")
		self.refused("annual", {"term_months": 12}, "annual_price")
		self.refused("perpetual", {}, "licence_fee", "annual_maintenance")
		self.refused("perpetual", {"licence_fee": 500000}, "annual_maintenance")

	def test_the_built_in_placeholder_is_not_a_price(self):
		self.refused("flow", {"billing_basis": "per_unit"}, "unit_price")

	def test_zero_and_nonsense_are_refused(self):
		for bad in (0, -5, "free", True, None):
			with self.subTest(bad=bad):
				self.refused("flow", {"unit_price": bad}, "unit_price")
		self.refused("annual", {"annual_price": 0}, "annual_price")

	def test_the_basis_decides_which_terms(self):
		self.refused("flow", {"billing_basis": "flat"}, "flat_monthly_charge")
		self.refused("flow", {"billing_basis": "percent_of_rent", "rent_fee_percent": 2}, "rent_fee_minimum_per_unit")
		self.check("flow", {"billing_basis": "flat", "flat_monthly_charge": 150000})
		self.check("flow", {"billing_basis": "percent_of_rent", "rent_fee_percent": 2, "rent_fee_minimum_per_unit": 0})

	def test_priced_licences_pass(self):
		self.check("flow", {"unit_price": 1200})
		self.check("annual", {"annual_price": 2400000, "term_months": 12})
		self.check("perpetual", {"licence_fee": 500000, "annual_maintenance": 250000})

	def test_staging_may_use_the_defaults(self):
		self.check("flow", {}, tenant={"id": "demo-estate", "staging": True})

	def test_refused_before_the_key_is_opened(self):
		with patch.object(lic, "tenant", return_value=CUSTOMER), patch.object(lic, "load_key") as load_key, patch("sys.stderr"), \
				self.assertRaises(SystemExit):
			lic.issue(args(tenant="lagoon-court", kid=None, plan="flow", mode=None, confirm=True, requested_by="Gabriel", term=[], licensed_units=40))
		load_key.assert_not_called()


if __name__ == "__main__":
	unittest.main()
