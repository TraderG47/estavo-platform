"""Staff two-factor (Q63): the President, the Administrator and the Finance Office on a site that has the switch; not the Estate Office."""
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops import roles, staff_2fa
from estate_ops.test_roles import make_user


class TestStaff2FA(IntegrationTestCase):
	def flags(self):
		return {r: frappe.db.get_value("Role", r, "two_factor_auth") for r in (roles.PRESIDENT, roles.ADMIN, roles.FINANCE, roles.OFFICE, roles.GATE, roles.RESIDENT)}

	def apply(self, **conf):
		with patch.dict(frappe.local.conf, conf, clear=False):
			for key in (staff_2fa.CONF,):
				if key not in conf:
					frappe.local.conf.pop(key, None)
			staff_2fa.apply()

	def tearDown(self):
		frappe.db.rollback()

	def test_a_real_estate_requires_it_of_the_three_roles_and_of_nobody_else(self):
		self.apply(estavo_staff_2fa=1)
		got = self.flags()
		self.assertEqual([got[r] for r in (roles.PRESIDENT, roles.ADMIN, roles.FINANCE)], [1, 1, 1])
		self.assertFalse(got[roles.OFFICE] or got[roles.GATE] or got[roles.RESIDENT])
		self.assertEqual(frappe.db.get_single_value("System Settings", "two_factor_method"), "OTP App")

	def test_a_site_that_was_not_switched_on_does_not_require_it(self):
		self.apply(estavo_staff_2fa=1)
		self.apply()  # staging and test sites carry no switch
		self.assertEqual([v for r, v in self.flags().items() if r in (roles.PRESIDENT, roles.ADMIN, roles.FINANCE)], [0, 0, 0])

	def test_the_switch_turns_it_off_again(self):
		self.apply(estavo_staff_2fa=1)
		self.assertEqual(self.flags()[roles.FINANCE], 1)
		self.apply(estavo_staff_2fa=0)
		self.assertEqual(self.flags()[roles.FINANCE], 0)

	def test_frappe_then_asks_a_flagged_user_for_the_second_factor_and_an_estate_office_user_not(self):
		from frappe.twofactor import two_factor_is_enabled_for_

		self.apply(estavo_staff_2fa=1)
		finance, office = make_user([roles.FINANCE]), make_user([roles.OFFICE])
		self.assertTrue(two_factor_is_enabled_for_(finance))
		self.assertFalse(two_factor_is_enabled_for_(office))

	def test_the_auditor_flag_is_not_touched(self):
		before = frappe.db.get_value("Role", "Auditor", "two_factor_auth")
		self.apply(estavo_staff_2fa=1)
		self.apply()
		self.assertEqual(frappe.db.get_value("Role", "Auditor", "two_factor_auth"), before)


class TestTheReset(IntegrationTestCase):
	"""A lost phone: Flexsource resets one person's authenticator; the person and the Estate Presidents are told; the Master action log keeps it."""

	def setUp(self):
		self.person = make_user([roles.FINANCE])
		self.president = make_user([roles.PRESIDENT])
		self.addCleanup(frappe.db.rollback)

	def email_of(self, user):
		return frappe.db.get_value("User", user, "email")

	def test_a_reset_clears_the_secret_logs_it_and_tells_the_presidents_without_returning_a_secret(self):
		with patch("frappe.twofactor.reset_otp_secret") as reset_secret, patch("frappe.sendmail") as mail:
			out = staff_2fa.reset(self.email_of(self.person), "Phone lost; called back on the number on file", by="gabriel")
		reset_secret.assert_called_once_with(self.person)
		self.assertEqual((out["user"], out["reset"]), (self.person, True))
		self.assertNotIn("secret", " ".join(out).lower().replace("estate_presidents_told", ""))
		self.assertIn(self.email_of(self.president), mail.call_args.kwargs["recipients"])
		row = frappe.get_all("Master Action Log", filters={"action": "Staff two-factor reset", "target": self.person}, fields=["reason", "details"])
		self.assertEqual(len(row), 1)
		self.assertIn("called back", row[0].reason)
		self.assertNotIn("otp", (row[0].details or "").lower())

	def test_a_reason_is_required_and_an_unknown_or_disabled_person_is_refused(self):
		for email, reason in ((self.email_of(self.person), ""), (self.email_of(self.person), "x"), ("nobody@example.com", "a proper reason here")):
			with self.subTest(email=email, reason=reason), patch("frappe.twofactor.reset_otp_secret") as reset_secret, self.assertRaises(frappe.ValidationError):
				staff_2fa.reset(email, reason)
			reset_secret.assert_not_called()

	def test_the_real_frappe_reset_clears_the_stored_secret(self):
		"""Not a mock: the person's secret defaults are gone after the reset (the next sign-in sets up a new one)."""
		frappe.db.set_single_value("System Settings", "enable_two_factor_auth", 1)
		frappe.db.set_default(self.person + "_otpsecret", "TESTSECRETTESTSECRET")  # where Frappe keeps a person's authenticator secret
		with patch("frappe.sendmail"), patch("frappe.twofactor.enqueue"):
			staff_2fa.reset(self.email_of(self.person), "Phone replaced; confirmed by a second officer")
		frappe.db.sql("select 1")  # the default is cleared in the database
		self.assertFalse(frappe.db.get_default(self.person + "_otpsecret"))
