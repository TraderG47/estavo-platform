"""Tests for estate_ops/licensing/core.py (signing, verification, schedule). No Frappe needed:
python3 -m unittest discover -s ops/tests"""
import copy
import datetime as dt
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

from estate_ops.licensing import core  # noqa: E402

D = dt.date.fromisoformat
SITE = "demo-estate.example.com"


def payload(**kw):
	p = {
		"v": 1, "kid": "test-1", "serial": "L-TEST-1", "tenant": "demo-estate", "site": SITE, "short_code": "DEM",
		"method": "company", "mode": "term", "start": "2027-01-01", "expiry": "2027-12-31", "grace_weeks": 2,
		"issued_at": "2027-01-01T09:00:00Z", "issuer": "test",
	}
	p.update(kw)
	return p


class Signing(unittest.TestCase):
	def setUp(self):
		self.key = Ed25519PrivateKey.generate()
		self.keys = {"test-1": core.public_key_b64(self.key)}

	def test_genuine_licence_verifies(self):
		doc = core.sign(payload(), self.key)
		self.assertEqual(core.verify(doc, self.keys, site=SITE)["serial"], "L-TEST-1")

	def test_edited_licence_is_rejected(self):
		doc = core.sign(payload(), self.key)
		for field, value in (("expiry", "2030-12-31"), ("mode", "perpetual"), ("grace_weeks", 4), ("site", "x.example.com")):
			with self.subTest(field=field):
				bad = copy.deepcopy(doc)
				bad["payload"][field] = value
				with self.assertRaises(core.LicenceInvalid):
					core.verify(bad, self.keys, site=SITE)

	def test_forged_with_another_key_is_rejected(self):
		forged = core.sign(payload(), Ed25519PrivateKey.generate())
		with self.assertRaisesRegex(core.LicenceInvalid, "bad signature"):
			core.verify(forged, self.keys, site=SITE)

	def test_unknown_key_id_is_rejected(self):
		doc = core.sign(payload(kid="other"), self.key)
		with self.assertRaisesRegex(core.LicenceInvalid, "unknown signing key"):
			core.verify(doc, self.keys, site=SITE)

	def test_licence_copied_to_another_site_is_rejected(self):
		doc = core.sign(payload(), self.key)
		with self.assertRaisesRegex(core.LicenceInvalid, "not other.example.com"):
			core.verify(doc, self.keys, site="other.example.com")

	def test_garbage_is_rejected(self):
		for doc in (None, "", "{", "[]", {"payload": {}}, {"payload": payload(), "sig": "x", "extra": 1}):
			with self.subTest(doc=doc), self.assertRaises(core.LicenceInvalid):
				core.verify(doc, self.keys, site=SITE)

	def test_payload_rules(self):
		cases = [
			dict(grace_weeks=0), dict(grace_weeks=5), dict(grace_weeks=True), dict(mode="lifetime"), dict(method="resident"),
			dict(mode="perpetual"),  # perpetual with an expiry
			dict(mode="demo", start="2027-01-01", expiry="2027-04-15"),  # demo longer than 3 months
			dict(start="2027-01-01", expiry="2032-01-01"),  # term longer than 5 years
			dict(expiry="2026-12-31"),  # before start
			dict(v=2),
		]
		for kw in cases:
			with self.subTest(kw=kw), self.assertRaises(core.LicenceInvalid):
				core.sign(payload(**kw), self.key)
		core.sign(payload(mode="perpetual", expiry=None), self.key)
		core.sign(payload(mode="demo", start="2026-12-18", expiry=core.add_months(D("2026-12-18"), 3).isoformat()), self.key)
		core.sign(payload(start="2027-01-01", expiry=core.add_years(D("2027-01-01"), 5).isoformat()), self.key)


class Schedule(unittest.TestCase):
	def state(self, today, **kw):
		return core.evaluate(payload(**kw), today=D(today))

	def test_term_timeline_with_each_grace_length(self):
		for g in (1, 2, 3, 4):
			with self.subTest(grace_weeks=g):
				expiry = D("2027-12-31")
				grace_until = expiry + dt.timedelta(days=7 * g)
				steps = [
					("2027-11-30", "active", True),   # 31 days left
					("2027-12-01", "warning", True),  # 30 days left
					("2027-12-23", "warning", True),  # 8 days left
					("2027-12-24", "cutoff", False),  # 7 days left: payment cut-off
					("2027-12-31", "cutoff", False),  # expiry day: still licensed, payments closed
					("2028-01-01", "grace", False),
					(grace_until.isoformat(), "grace", False),
					((grace_until + dt.timedelta(days=1)).isoformat(), "hold", False),
				]
				for today, status, payments in steps:
					s = self.state(today, grace_weeks=g)
					self.assertEqual((today, s.status, s.payments_open), (today, status, payments))
				self.assertEqual(s.cutoff_on, D("2027-12-24"))
				self.assertEqual(s.hold_from, grace_until + dt.timedelta(days=1))

	def test_demo_expires_and_is_flagged(self):
		expiry = core.add_months(D("2026-12-18"), 1)
		self.assertEqual(expiry, D("2027-01-17"))
		s = self.state("2026-12-20", mode="demo", start="2026-12-18", expiry=expiry.isoformat(), grace_weeks=1)
		self.assertTrue(s.demo)
		self.assertEqual(s.status, "warning")  # a 1-month demo is always within 30 days of its end
		s = self.state("2027-01-25", mode="demo", start="2026-12-18", expiry=expiry.isoformat(), grace_weeks=1)
		self.assertEqual(s.status, "hold")

	def test_perpetual_never_expires(self):
		for today in ("2027-01-01", "2040-06-30", "2099-12-31"):
			s = self.state(today, mode="perpetual", expiry=None)
			self.assertEqual((s.status, s.payments_open, s.expiry), ("active", True, None))

	def test_missing_or_invalid_licence_starts_grace_then_hold(self):
		since = D("2027-03-01")
		s = core.evaluate(None, today=since, invalid_reason="bad signature", invalid_since=since)
		self.assertEqual((s.status, s.valid, s.payments_open, s.reason), ("grace", False, False, "bad signature"))
		self.assertEqual(s.grace_until, D("2027-03-07"))  # 1 week by default
		self.assertEqual(core.evaluate(None, today=D("2027-03-08"), invalid_since=since).status, "hold")
		# the last valid licence's grace applies, and the clock is not restarted by a later day
		s = core.evaluate(None, today=D("2027-03-20"), invalid_since=since, fallback_grace_weeks=3)
		self.assertEqual((s.status, s.grace_until), ("grace", D("2027-03-21")))

	def test_renewal_restores_service(self):
		held = self.state("2028-02-01")
		renewed = self.state("2028-02-01", start="2028-02-01", expiry="2029-01-31")
		self.assertEqual((held.status, renewed.status, renewed.payments_open), ("hold", "active", True))

	def test_warnings_once_each(self):
		sent = set()
		got = []
		for today in ("2027-11-30", "2027-12-01", "2027-12-02", "2027-12-17", "2027-12-24", "2027-12-30", "2027-12-31", "2028-01-02"):
			s = self.state(today)
			w = core.warning_due(s, sent)
			if w:
				got.append((today, w))
			sent.update(core.crossed(s))
		self.assertEqual(got, [("2027-12-01", 30), ("2027-12-17", 14), ("2027-12-24", 7), ("2027-12-30", 1)])

	def test_missed_days_send_only_the_latest_warning(self):
		s = self.state("2027-12-26")  # 5 days left, nothing sent yet
		self.assertEqual(core.warning_due(s, set()), 7)


if __name__ == "__main__":
	unittest.main()


class ResidentPaid(unittest.TestCase):
	"""Method 2 (9.3): the fee terms are in the signed licence, and a resident-paid licence has no expiry."""

	def setUp(self):
		self.key = Ed25519PrivateKey.generate()
		self.keys = {"test-1": core.public_key_b64(self.key)}

	def resident(self, **fee):
		terms = {"basis": "percent", "value": 5, "unpaid_days": 14}
		terms.update(fee)
		return payload(method="resident", mode="perpetual", expiry=None, fee=terms)

	def test_a_resident_paid_licence_carries_its_fee_terms(self):
		doc = core.sign(self.resident(), self.key)
		p = core.verify(doc, self.keys, site=SITE)
		self.assertEqual(p["fee"], {"basis": "percent", "value": 5, "unpaid_days": 14})
		st = core.evaluate(p, today=core.dt.date(2030, 1, 1))
		self.assertEqual((st.status, st.method, st.fee["value"]), ("active", "resident", 5))
		core.sign(self.resident(basis="fixed", value=50000), self.key)

	def test_bad_fee_terms_are_refused(self):
		for fee in ({"value": 0}, {"value": 21}, {"basis": "fixed", "value": 12.5}, {"basis": "other"}, {"unpaid_days": 0},
				{"unpaid_days": 91}, {"value": True}):
			with self.assertRaises(core.LicenceInvalid, msg=str(fee)):
				core.sign(self.resident(**fee), self.key)

	def test_resident_paid_has_no_expiry_and_company_paid_no_fee(self):
		with self.assertRaises(core.LicenceInvalid):
			core.sign(payload(method="resident", fee={"basis": "percent", "value": 5, "unpaid_days": 14}), self.key)
		with self.assertRaises(core.LicenceInvalid):
			core.sign(payload(fee={"basis": "percent", "value": 5, "unpaid_days": 14}), self.key)
		with self.assertRaises(core.LicenceInvalid):
			core.sign(payload(method="resident", mode="perpetual", expiry=None), self.key)  # no terms

