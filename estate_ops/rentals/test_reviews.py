"""Rent module R4: rent reviews (notice period and period-boundary checks, accept / object, regeneration from the effective date with invoiced rows untouched, history)."""
from unittest.mock import patch

import frappe
from frappe.utils import add_days, add_months, flt, getdate, today

from estate_ops.rentals import invoicing, review_page, reviews, schedule
from estate_ops.rentals.test_invoicing import InvoiceBase
from estate_ops.utils.estate_test_fixtures import set_estate_setting


class ReviewBase(InvoiceBase):
	def setUp(self):
		super().setUp()
		set_estate_setting(self, self.company, rent_review_notice_months_monthly=1, rent_review_notice_months_longer=3)
		p = patch.object(reviews.secrets, "token_urlsafe", return_value="tok-" + frappe.generate_hash(length=10))
		self.token = p.start().return_value
		self.addCleanup(p.stop)

	def amounts(self, lease):
		return {r.sequence: flt(r.rent_amount) for r in self.rows(lease)}

	def draft(self, lease, **kw):
		kw.setdefault("reason", "Market rent")
		kw.setdefault("percent", 10)
		return reviews.create(lease.name, **kw)


class TestDatesAndRules(ReviewBase):
	def test_the_suggested_date_is_the_first_period_start_after_the_notice_period(self):
		doc = self.monthly()
		suggested = reviews.suggest_date(doc)
		self.assertGreaterEqual(suggested, getdate(add_months(today(), 1)))
		self.assertIn(suggested, [getdate(r.period_start) for r in self.rows(doc)])
		self.assertLess(suggested, getdate(add_months(today(), 2)))

	def test_a_yearly_lease_uses_the_longer_notice(self):
		doc = self.lease()  # yearly, started 30 days ago: its only period start is the lease start
		self.assertEqual(reviews.notice_months(doc), 3)

	def test_a_date_that_is_not_a_period_start_is_refused_and_the_message_names_one_that_fits(self):
		doc = self.monthly()
		with self.assertRaisesRegex(frappe.ValidationError, "first day of a rent period"):
			self.draft(doc, effective_date=str(add_days(reviews.suggest_date(doc), 3)))

	def test_the_percentage_makes_the_new_rent_and_a_no_change_is_refused(self):
		doc = self.monthly()
		rv = frappe.get_doc("Rent Review", self.draft(doc, percent=10))
		self.assertEqual((flt(rv.current_rent), flt(rv.new_rent), rv.status), (250000.0, 275000.0, "Draft"))
		rv.db_set("status", "Withdrawn")
		with self.assertRaises(frappe.ValidationError):
			self.draft(doc, new_rent=250000)
		with self.assertRaises(frappe.ValidationError):
			self.draft(doc, reason="x")

	def test_a_reason_is_needed_and_only_one_review_is_open(self):
		doc = self.monthly()
		self.draft(doc)
		with self.assertRaisesRegex(frappe.ValidationError, "still open"):
			self.draft(doc)

	def test_serving_checks_the_notice_period_against_today(self):
		doc = self.monthly()
		early = reviews.boundaries(doc)[0]  # sooner than a month away
		self.assertLess(early, getdate(add_months(today(), 1)))
		name = self.draft(doc, effective_date=str(early))
		with self.assertRaisesRegex(frappe.ValidationError, "notice"):
			reviews.serve(name)
		self.assertEqual(frappe.db.get_value("Rent Review", name, "status"), "Draft")

	def test_a_date_on_an_invoiced_period_is_refused(self):
		doc = self.monthly(start=add_days(today(), -40))
		invoicing.daily(self.company)  # rows 1 and 2 are due or invoiced
		invoiced = [getdate(r.period_start) for r in self.rows(doc) if r.invoice]
		self.assertTrue(invoiced)
		with self.assertRaises(frappe.ValidationError):
			self.draft(doc, effective_date=str(invoiced[-1]))


class TestTheFlow(ReviewBase):
	def serve(self, doc, **kw):
		name = self.draft(doc, **kw)
		reviews.serve(name)
		return name

	def test_serving_makes_the_pdf_and_the_link_and_mails_the_renter(self):
		doc = self.monthly()
		with patch.object(reviews, "_tell_renter") as sent:
			name = self.serve(doc)
		rv = frappe.get_doc("Rent Review", name)
		self.assertEqual((rv.status, str(rv.notice_date)), ("Notice served", today()))
		self.assertTrue(rv.notice_file and rv.notice_file.endswith(".pdf"))
		self.assertTrue(sent.called)
		self.assertTrue(reviews.page_state(self.token)["ok"])
		self.assertIn("275,000.00", reviews.page_state(self.token)["new_rent"])

	def test_accepting_changes_the_unbilled_rows_from_the_effective_date_and_nothing_before(self):
		doc = self.monthly()
		invoicing.daily(self.company)  # row 1 is invoiced
		before = self.amounts(doc)
		name = self.serve(doc)
		eff = getdate(frappe.db.get_value("Rent Review", name, "effective_date"))
		self.assertEqual(self.amounts(doc), before)  # nothing changes until it is binding
		reviews.respond(self.token, "accept")
		after = {r.sequence: (flt(r.rent_amount), getdate(r.period_start)) for r in self.rows(doc)}
		self.assertTrue(all(a == before[s] for s, (a, d) in after.items() if d < eff))
		self.assertTrue(all(a == 275000.0 for s, (a, d) in after.items() if d >= eff))
		self.assertEqual(before[1], 250000.0)  # the invoiced row never changed
		self.assertEqual(frappe.db.get_value("Rent Review", name, "status"), "Accepted")

	def test_an_objection_leaves_the_rent_alone_until_staff_confirm_it(self):
		doc = self.monthly()
		name = self.serve(doc)
		before = self.amounts(doc)
		with patch.object(reviews, "_alert_objection") as alerted:
			reviews.respond(self.token, "object", "too much")
		self.assertTrue(alerted.called)
		self.assertEqual((frappe.db.get_value("Rent Review", name, "status"), self.amounts(doc)), ("Objected", before))
		with self.assertRaises(frappe.ValidationError):
			reviews.respond(self.token, "accept")  # already answered
		reviews.confirm(name, "agreed after a call")
		self.assertIn(275000.0, self.amounts(doc).values())

	def test_an_objection_needs_a_reason_and_the_answer_must_be_known(self):
		doc = self.monthly()
		self.serve(doc)
		for args in (("object", ""), ("maybe", "x")):
			with self.assertRaises(frappe.ValidationError):
				reviews.respond(self.token, *args)

	def test_withdrawing_puts_the_rows_back(self):
		doc = self.monthly()
		before = self.amounts(doc)
		name = self.serve(doc)
		reviews.respond(self.token, "accept")
		self.assertNotEqual(self.amounts(doc), before)
		reviews.withdraw(name, "landlord changed his mind")
		self.assertEqual(self.amounts(doc), before)
		with self.assertRaises(frappe.ValidationError):
			reviews.withdraw(name, "again")

	def test_silence_makes_it_binding_the_day_before_the_first_rent_is_invoiced(self):
		set_estate_setting(self, self.company, rent_review_notice_months_monthly=0)
		doc = self.monthly(start=add_months(add_days(today(), 8), -1))  # period 2 starts in 8 days, invoiced from 7 days before
		invoicing.daily(self.company)
		name = self.serve(doc, effective_date=str(add_days(today(), 8)))
		self.assertEqual(frappe.db.get_value("Rent Review", name, "status"), "Notice served")
		self.assertEqual(reviews.daily(self.company)["accepted"], 1)
		self.assertEqual(frappe.db.get_value("Rent Review", name, "status"), "Accepted")
		self.assertEqual(self.amounts(doc)[2], 275000.0)

	def test_a_review_whose_date_has_come_is_marked_in_force_and_logged(self):
		set_estate_setting(self, self.company, rent_review_notice_months_monthly=0)
		doc = self.monthly(start=add_months(add_days(today(), 8), -1))
		name = self.serve(doc, effective_date=str(add_days(today(), 8)))
		reviews.respond(self.token, "accept")
		frappe.db.set_value("Rent Review", name, "effective_date", today())  # the day arrives
		reviews.daily(self.company)
		self.assertEqual(frappe.db.get_value("Rent Review", name, "status"), "Effective")
		self.assertTrue(frappe.db.exists("Lease Change Log", {"lease": doc.name, "field": "Rent", "new_value": "275000.0"}))
		self.assertEqual(reviews.current_rent(doc, add_days(today(), 1)), 275000.0)

	def test_the_history_lists_the_lease_rent_then_each_review(self):
		doc = self.monthly()
		self.serve(doc)
		reviews.respond(self.token, "accept")
		hist = reviews.history(doc.name)
		self.assertEqual([h["rent"] for h in hist], [250000.0, 275000.0])
		self.assertTrue(hist[1]["notice_file"])

	def test_a_renewal_continues_at_the_rent_in_force(self):
		doc = self.monthly()
		self.serve(doc)
		reviews.respond(self.token, "accept")
		new = frappe.get_doc("Lease", leases_renew(doc))
		self.assertEqual(flt(new.rent_amount), 275000.0)


def leases_renew(doc):
	from estate_ops.rentals import leases

	return leases.renew(doc.name, str(add_days(doc.end_date, 1)), str(add_days(add_months(add_days(doc.end_date, 1), 12), -1)))


class TestThePage(ReviewBase):
	def test_a_wrong_link_shows_nothing(self):
		self.assertEqual(reviews.page_state("nonsense"), {"ok": False})
		self.assertEqual(review_page.state(None), {"ok": False})

	def test_the_page_answers_and_redirects_back(self):
		doc = self.monthly()
		reviews.serve(self.draft(doc))
		self.assertTrue(review_page.state(self.token)["open"])
		with patch.object(frappe, "form_dict", frappe._dict()):
			review_page.act(self.token, "object", "")  # no reason: a plain line, not an error
		self.assertTrue(review_page.take_flash(self.token))
		self.assertEqual(frappe.local.response.get("location"), f"/rent-review/{self.token}")
		review_page.act(self.token, "accept")
		self.assertEqual(review_page.state(self.token)["answer"], "Accepted")
