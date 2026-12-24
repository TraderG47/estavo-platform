"""The arithmetic of the licence credit (estate_ops/licensing/billing.py): a month's charge, the prepayment, the target and the sweep."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from estate_ops.licensing import billing, core  # noqa: E402


def flow(**over):
	terms = {**core.default_terms("flow"), "licensed_units": 20, "unit_price": 1000, "onboarding_fee": 50000, **over}
	core.validate_terms("flow", terms)
	return terms


class TestCharges(unittest.TestCase):
	def test_per_unit_follows_the_count_with_the_licensed_number_as_the_floor(self):
		t = flow()
		self.assertEqual(billing.expected_monthly_charge("flow", t, 12), 20000)  # never below the 20 licensed units
		self.assertEqual(billing.expected_monthly_charge("flow", t, 20), 20000)
		self.assertEqual(billing.expected_monthly_charge("flow", t, 23), 23000)  # unit 21 is accepted and billed
		self.assertEqual(billing.expected_monthly_charge("flow", t, None), 20000)
		self.assertEqual(billing.billable_units(t, 23), 23)

	def test_the_minimum_monthly_charge_is_a_floor(self):
		self.assertEqual(billing.expected_monthly_charge("flow", flow(minimum_monthly_charge=30000), 20), 30000)

	def test_flat_and_rent_bases(self):
		self.assertEqual(billing.expected_monthly_charge("flow", flow(billing_basis="flat", flat_monthly_charge=90000, sweep_cap_percent=0), 50), 90000)
		rent = flow(billing_basis="percent_of_rent", rent_fee_percent=4, rent_fee_minimum_per_unit=500)
		self.assertEqual(billing.expected_monthly_charge("flow", rent, 20), 10000)  # the floor: the fee itself is swept per rent payment

	def test_only_flow_has_a_monthly_charge(self):
		for plan in ("annual", "perpetual", None):
			self.assertEqual(billing.expected_monthly_charge(plan, {"licensed_units": 5}, 9), 0)
			self.assertEqual(billing.required_prepayment(plan, {}), 0)
			self.assertEqual(billing.target_balance(plan, {}), 0)

	def test_the_prepayment_is_the_onboarding_fee_plus_the_months(self):
		self.assertEqual(billing.required_prepayment("flow", flow()), 50000 + 2 * 20000)  # two prepaid months (Q48)
		self.assertEqual(billing.required_prepayment("flow", flow(prepay_months_at_onboarding=0, onboarding_fee=0)), 0)
		rent = flow(billing_basis="percent_of_rent", rent_fee_percent=4, rent_fee_minimum_per_unit=500, onboarding_fee=0)
		self.assertEqual(billing.required_prepayment("flow", rent), 10000)  # one month, held as a deposit

	def test_the_target_is_next_months_charge_plus_the_buffer(self):
		self.assertEqual(billing.target_balance("flow", flow(wallet_buffer=5000)), 25000)
		self.assertEqual(billing.target_balance("flow", flow(wallet_target_months=2)), 40000)
		self.assertEqual(billing.target_balance("flow", flow(), 25), 25000)


class TestTopUpFee(unittest.TestCase):
	def test_paystacks_fee_matches_what_it_charged_in_test_mode(self):
		self.assertEqual(billing.paystack_fee_kobo(1_000_000), 25_000)  # 10,000: 1.5% + 100 = 250 (as in the test payments)
		self.assertEqual(billing.paystack_fee_kobo(1_530_000), 32_950)  # 15,300 -> 329.50
		self.assertEqual(billing.paystack_fee_kobo(200_000), 3_000)  # under 2,500 no flat fee
		self.assertEqual(billing.paystack_fee_kobo(250_000), 3_750 + 10_000)
		self.assertEqual(billing.paystack_fee_kobo(10**9), 200_000)  # capped at 2,000

	def test_the_gross_leaves_exactly_the_amount_and_is_the_smallest_that_does(self):
		for net in (100_000, 123_456, 240_000, 245_000, 246_000, 250_000, 1_000_000, 5_000_000, 13_000_000, 13_500_000, 20_000_000, 99_999_999):
			g = billing.gross_for_net_kobo(net)
			self.assertGreaterEqual(g - billing.paystack_fee_kobo(g), net, net)
			self.assertLess((g - 1) - billing.paystack_fee_kobo(g - 1), net, net)  # one kobo less would fall short
			self.assertLessEqual(g - billing.paystack_fee_kobo(g) - net, 2, net)  # and it overshoots by at most a kobo or two

	def test_the_quote_for_a_client_who_bears_the_fee_and_for_one_who_does_not(self):
		q = billing.topup_quote(10000, "client")
		self.assertEqual((q["credited"], q["bearer"]), (10000.0, "client"))
		self.assertEqual(q["total"], q["credited"] + q["fee"])
		self.assertAlmostEqual(q["fee"], 253.81, places=2)
		free = billing.topup_quote(10000, "flexsource")
		self.assertEqual((free["credited"], free["fee"], free["total"]), (10000.0, 0.0, 10000.0))

	def test_the_licence_term(self):
		self.assertEqual(core.default_terms("flow")["topup_fee_bearer"], "client")
		for plan in ("annual", "perpetual"):
			self.assertEqual(core.default_terms(plan)["topup_fee_bearer"], "client")
		core.validate_terms("flow", {**core.default_terms("flow"), "licensed_units": 5, "topup_fee_bearer": "flexsource"})
		with self.assertRaises(core.LicenceInvalid):
			core.validate_terms("flow", {**core.default_terms("flow"), "licensed_units": 5, "topup_fee_bearer": "nobody"})


class TestMonthEnd(unittest.TestCase):
	def test_flow_bills_a_unit_added_mid_month_once_for_that_month(self):
		t = flow()  # 20 licensed units at 1,000
		self.assertEqual(billing.month_end_extra("flow", t, 18, 18), ("true_up", 0.0))  # below the licence: the 20 were debited on the 1st
		self.assertEqual(billing.month_end_extra("flow", t, 20, 21), ("true_up", 1000.0))  # unit 21 is accepted and billed
		self.assertEqual(billing.month_end_extra("flow", t, 22, 25), ("true_up", 3000.0))  # 22 were debited on the 1st
		self.assertEqual(billing.month_end_extra("flow", t, 5, 21), ("true_up", 1000.0))  # the floor was 20 on the 1st

	def test_removing_units_before_the_first_and_adding_them_back_gains_nothing(self):
		t = flow()
		honest = billing.expected_monthly_charge("flow", t, 25) + billing.month_end_extra("flow", t, 25, 25)[1]
		gamed = billing.expected_monthly_charge("flow", t, 20) + billing.month_end_extra("flow", t, 20, 25)[1]  # 5 units off on the 1st, back on the 2nd
		self.assertEqual(honest, gamed)

	def test_annual_and_own_pay_overage_at_the_overage_price(self):
		for plan in ("annual", "perpetual"):
			terms = {**core.default_terms(plan), "licensed_units": 20, "overage_unit_price": 800}
			self.assertEqual(billing.month_end_extra(plan, terms, 20, 20), ("overage", 0.0))
			self.assertEqual(billing.month_end_extra(plan, terms, 20, 23), ("overage", 2400.0))

	def test_flat_and_unknown_plans_have_no_extra(self):
		flat = flow(billing_basis="flat", flat_monthly_charge=90000, sweep_cap_percent=0)
		self.assertEqual(billing.month_end_extra("flow", flat, 20, 99), ("true_up", 0.0))
		self.assertEqual(billing.month_end_extra(None, {}, 1, 9), ("", 0.0))
		self.assertEqual(billing.unit_rate("flow", flat), 0.0)

	def test_the_rent_basis_uses_the_per_unit_minimum(self):
		rent = flow(billing_basis="percent_of_rent", rent_fee_percent=4, rent_fee_minimum_per_unit=500)
		self.assertEqual(billing.month_end_extra("flow", rent, 20, 22), ("true_up", 1000.0))


class TestSweep(unittest.TestCase):
	def share(self, amount_naira, balance_naira=0, pending_naira=0, **kw):
		return billing.sweep_share_kobo("flow", kw.pop("terms", flow()), billing.to_kobo(amount_naira), billing.to_kobo(balance_naira),
		                                billing.to_kobo(pending_naira), **kw)

	def test_the_cap_applies(self):
		self.assertEqual(self.share(10000), billing.to_kobo(300))  # 3% of 10,000, the target (20,000) is far off

	def test_it_is_zero_once_the_target_is_reached_and_partial_near_it(self):
		self.assertEqual(self.share(10000, balance_naira=20000), 0)
		self.assertEqual(self.share(10000, balance_naira=25000), 0)
		self.assertEqual(self.share(10000, balance_naira=19900), billing.to_kobo(100))  # only 100 is missing
		self.assertEqual(self.share(10000, balance_naira=19000, pending_naira=900), billing.to_kobo(100))  # pending counts as on its way

	def test_never_more_than_the_cap_and_never_negative(self):
		for amount in (1, 7, 100, 12345.67, 1_000_000):
			share = self.share(amount)
			self.assertTrue(0 <= share <= billing.to_kobo(amount) * 3 // 100, amount)

	def test_flat_and_other_plans_have_no_sweep(self):
		self.assertEqual(self.share(10000, terms=flow(billing_basis="flat", flat_monthly_charge=90000, sweep_cap_percent=0)), 0)
		for plan in ("annual", "perpetual", None):
			self.assertEqual(billing.sweep_share_kobo(plan, {"licensed_units": 5}, 1_000_000, 0), 0)
		self.assertEqual(billing.sweep_share_kobo("flow", flow(), 0, 0), 0)

	def test_rent_is_a_percentage_of_the_rent_part_only(self):
		rent = flow(billing_basis="percent_of_rent", rent_fee_percent=4, rent_fee_minimum_per_unit=500)
		self.assertEqual(billing.sweep_share_kobo("flow", rent, billing.to_kobo(120000), 0), billing.to_kobo(4800))  # the whole payment is rent
		self.assertEqual(billing.sweep_share_kobo("flow", rent, billing.to_kobo(150000), 0, rent_kobo=billing.to_kobo(120000)), billing.to_kobo(4800))  # levies are never swept
		self.assertEqual(billing.sweep_share_kobo("flow", rent, billing.to_kobo(150000), 10**12, rent_kobo=billing.to_kobo(120000)), billing.to_kobo(4800))  # not limited by the balance
		self.assertEqual(billing.sweep_share_kobo("flow", rent, billing.to_kobo(5000), 0, rent_kobo=billing.to_kobo(999999)), billing.to_kobo(200))  # never beyond the payment

	def test_kobo_round_trip(self):
		self.assertEqual(billing.to_kobo(1234.565), 123457)
		self.assertEqual(billing.to_naira(123457), 1234.57)


if __name__ == "__main__":
	unittest.main()
