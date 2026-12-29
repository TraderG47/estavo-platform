"""Rent module R2a: leases and their documents (rent spec sections 4 and 5)."""
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_months, today

from estate_ops.rentals import leases, occupancy, owners, schedule
from estate_ops.utils.estate_test_fixtures import make_company, make_unit, set_estate_setting
from estate_ops.utils.role_users import make_user


class Base(IntegrationTestCase):
	def setUp(self):
		self.company = make_company("Lease Hall Estate")
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(frappe.set_user, "Administrator")
		for target in (patch.object(owners, "enabled", return_value=True), patch("estate_ops.services.service_enabled", return_value=True),
		               patch("estate_ops.services.any_enabled", return_value=True)):
			target.start()
			self.addCleanup(target.stop)
		p = patch.object(schedule, "require_whole_term")  # these tests are about leases, with dates chosen for their own windows; test_schedule.py tests the real rule
		p.start()
		self.addCleanup(p.stop)
		set_estate_setting(self, self.company, rent_offer_monthly=1, rent_offer_quarterly=1, rent_offer_half_yearly=1, rent_offer_yearly=1, lease_needs_signed_agreement=1)
		self.unit = make_unit(self.company, lettable=1)
		self.renters = []
		for n in ("Renter One", "Renter Two"):
			name = f"{n} {frappe.generate_hash(length=5)}"
			frappe.get_doc({"doctype": "Customer", "customer_name": name, "customer_type": "Individual"}).insert(ignore_permissions=True)
			self.renters.append(name)

	def lease(self, start=None, end=None, unit=None, save=True, renters=None, **kw):
		doc = frappe.get_doc({"doctype": "Lease", "unit": (unit or self.unit).name, "start_date": start or add_days(today(), -30), "end_date": end or add_days(add_months(start or add_days(today(), -30), 12), -1),
		                      "rent_frequency": "Yearly", "rent_amount": 1200000, "renters": [{"customer": c} for c in (self.renters[:1] if renters is None else renters)], **kw})
		if save:
			doc.insert(ignore_permissions=True)
		return doc

	def agreement(self, lease, **kw):
		return frappe.get_doc({"doctype": "Lease Document", "lease": lease.name, "doc_type": "Signed agreement", "file": f"/private/files/{frappe.generate_hash(length=6)}.pdf",
		                       "signed_on": today(), **kw}).insert(ignore_permissions=True)

	def active(self, **kw):
		doc = self.lease(**kw)
		self.agreement(doc)
		leases.activate(doc.name)
		return frappe.get_doc("Lease", doc.name)


class TestCreatingALease(Base):
	def test_the_first_renter_is_the_lead_and_is_billed(self):
		doc = self.lease(renters=self.renters)
		self.assertEqual([r.is_lead for r in doc.renters], [1, 0])
		self.assertEqual(doc.billing_customer, self.renters[0])
		self.assertEqual((doc.status, doc.company), ("Draft", self.company))

	def test_lead_days_default_by_frequency(self):
		for freq, days in (("Monthly", 7), ("Quarterly", 14), ("Half-yearly", 21), ("Yearly", 30)):
			with self.subTest(freq=freq):
				self.assertEqual(self.lease(rent_frequency=freq, unit=make_unit(self.company, lettable=1)).invoice_lead_days, days)

	def test_the_rules(self):
		bad = (dict(end=add_days(today(), -40)), dict(rent_amount=0), dict(grace_days=-1), dict(renters=[]), dict(rent_frequency="Weekly"))
		for kw in bad:
			with self.subTest(kw=kw), self.assertRaises(frappe.ValidationError):
				self.lease(unit=make_unit(self.company, lettable=1), **kw)
		with self.assertRaises(frappe.ValidationError):
			self.lease(unit=make_unit(self.company, lettable=0))  # not lettable
		with self.assertRaises(frappe.ValidationError):
			self.lease(renters=[self.renters[0], self.renters[0]])  # the same renter twice

	def test_a_frequency_the_estate_does_not_offer_is_refused(self):
		set_estate_setting(self, self.company, rent_offer_monthly=0)
		with self.assertRaises(frappe.ValidationError):
			self.lease(rent_frequency="Monthly")
		self.lease(rent_frequency="Quarterly", unit=make_unit(self.company, lettable=1))

	def test_nothing_is_made_where_rentals_are_off(self):
		with patch.object(owners, "enabled", return_value=False), self.assertRaises(frappe.ValidationError):
			self.lease()

	def test_the_status_is_not_edited_by_hand(self):
		doc = self.lease()
		doc.status = "Active"
		with self.assertRaises(frappe.ValidationError):
			doc.save(ignore_permissions=True)

	def test_a_lease_cannot_be_deleted(self):
		doc = self.lease()
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc("Lease", doc.name, force=True)


class TestActivating(Base):
	def test_a_signed_agreement_is_needed_first(self):
		doc = self.lease()
		with self.assertRaises(frappe.ValidationError):
			leases.activate(doc.name)
		self.agreement(doc)
		self.assertEqual(leases.activate(doc.name), "Active")
		got = frappe.get_doc("Lease", doc.name)
		self.assertEqual(got.activated_by, frappe.session.user)

	def test_an_estate_may_switch_the_rule_off(self):
		set_estate_setting(self, self.company, lease_needs_signed_agreement=0)
		doc = self.lease()
		self.assertEqual(leases.activate(doc.name), "Active")

	def test_a_superseded_agreement_does_not_count_but_its_replacement_does(self):
		doc = self.lease()
		first = self.agreement(doc)
		second = self.agreement(doc)
		self.assertEqual(frappe.db.get_value("Lease Document", first.name, "superseded"), 1)
		self.assertEqual(leases.signed_agreement(doc.name), second.name)

	def test_only_the_president_administrator_and_office_activate(self):
		doc = self.lease()
		self.agreement(doc)
		for role in ("Finance Office", "Auditor", "Resident", "Landlord"):
			frappe.set_user(make_user(role))
			with self.subTest(role=role), self.assertRaises(frappe.PermissionError):
				leases.activate(doc.name)
		frappe.set_user(make_user("Estate Office"))
		self.assertEqual(leases.activate(doc.name), "Active")

	def test_one_live_lease_per_unit_on_any_date(self):
		self.active(start=add_days(today(), -30), end=add_days(today(), 100))
		second = self.lease(start=add_days(today(), 50), end=add_days(today(), 400))  # a draft may overlap: it is not live
		self.agreement(second)
		with self.assertRaises(frappe.ValidationError):
			leases.activate(second.name)
		third = self.lease(start=add_days(today(), 101), end=add_days(today(), 400))  # the day after: fine
		self.agreement(third)
		self.assertEqual(leases.activate(third.name), "Active")

	def test_a_draft_only_is_activated(self):
		doc = self.active()
		with self.assertRaises(frappe.ValidationError):
			leases.activate(doc.name)


class TestAfterActivation(Base):
	def test_the_terms_are_not_edited_on_the_form(self):
		doc = self.active()
		for field, value in (("rent_amount", 1), ("start_date", add_days(today(), -60)), ("end_date", add_days(today(), 500)), ("rent_frequency", "Monthly")):
			with self.subTest(field=field):
				d = frappe.get_doc("Lease", doc.name)
				d.set(field, value)
				with self.assertRaises(frappe.ValidationError):
					d.save(ignore_permissions=True)

	def test_dates_and_frequency_change_with_a_reason_and_are_logged_but_the_rent_never_this_way(self):
		doc = self.active()
		new_end = str(add_days(today(), 400))
		with self.assertRaises(frappe.ValidationError):
			leases.change_terms(doc.name, "end_date", new_end, "")
		leases.change_terms(doc.name, "end_date", new_end, "extended by agreement")
		leases.change_terms(doc.name, "rent_frequency", "Quarterly", "the renter asked")
		self.assertEqual(str(frappe.db.get_value("Lease", doc.name, "end_date")), new_end)
		log = frappe.get_all("Lease Change Log", filters={"lease": doc.name}, fields=["field", "old_value", "new_value", "reason", "changed_by"])
		self.assertEqual({(r.field, r.new_value, r.reason) for r in log}, {("End date", new_end, "extended by agreement"), ("Rent paid", "Quarterly", "the renter asked")})
		with self.assertRaises(frappe.ValidationError):
			leases.change_terms(doc.name, "rent_amount", "5", "cheaper")  # a rent review does that (R4)

	def test_a_change_that_would_overlap_another_live_lease_is_refused(self):
		doc = self.active(start=add_days(today(), -30), end=add_days(today(), 100))
		other = self.lease(start=add_days(today(), 150), end=add_days(today(), 500))
		self.agreement(other)
		leases.activate(other.name)
		with self.assertRaises(frappe.ValidationError):
			leases.change_terms(doc.name, "end_date", str(add_days(today(), 200)), "overstay")

	def test_the_change_log_cannot_be_deleted(self):
		doc = self.active()
		leases.change_terms(doc.name, "end_date", str(add_days(today(), 400)), "extended")
		name = frappe.get_all("Lease Change Log", filters={"lease": doc.name}, pluck="name")[0]
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc("Lease Change Log", name, force=True)


class TestRenewal(Base):
	def test_a_renewal_is_a_new_linked_draft_and_the_old_term_is_renewed_when_it_starts(self):
		old = self.active(start=add_days(today(), -300), end=add_days(today(), 65))
		new_name = leases.renew(old.name, str(add_days(today(), 66)), str(add_days(today(), 430)), 1400000)
		new = frappe.get_doc("Lease", new_name)
		self.assertEqual((new.status, new.renewed_from, float(new.rent_amount), new.billing_customer), ("Draft", old.name, 1400000, self.renters[0]))
		self.assertEqual(frappe.db.get_value("Lease", old.name, "rent_amount"), 1200000)  # the old term stays exactly as signed
		self.agreement(new)
		leases.activate(new_name)
		o = frappe.get_doc("Lease", old.name)
		self.assertEqual((o.status, o.renewed_to), ("Renewed", new_name))

	def test_only_one_renewal_and_only_of_a_running_lease(self):
		old = self.active(start=add_days(today(), -300), end=add_days(today(), 65))
		leases.renew(old.name, str(add_days(today(), 66)), str(add_days(today(), 430)))
		with self.assertRaises(frappe.ValidationError):
			leases.renew(old.name, str(add_days(today(), 67)), str(add_days(today(), 431)))
		draft = self.lease(unit=make_unit(self.company, lettable=1))
		with self.assertRaises(frappe.ValidationError):
			leases.renew(draft.name, str(add_days(today(), 400)), str(add_days(today(), 800)))


class TestTheDailyRoll(Base):
	def test_a_lease_shows_as_expiring_inside_its_window_and_expires_after_its_end(self):
		soon = self.active(start=add_days(today(), -300), end=add_days(today(), 60))  # yearly: 90-day window
		far = self.active(start=add_days(today(), -30), end=add_days(today(), 335), unit=make_unit(self.company, lettable=1))
		over = self.active(start=add_days(today(), -400), end=add_days(today(), 10), unit=make_unit(self.company, lettable=1))
		frappe.db.set_value("Lease", over.name, "end_date", add_days(today(), -2))  # it ran out
		leases.daily()
		self.assertEqual([frappe.db.get_value("Lease", n, "status") for n in (soon.name, far.name, over.name)], ["Expiring", "Active", "Expired"])

	def test_a_renewed_lease_is_not_expired(self):
		old = self.active(start=add_days(today(), -300), end=add_days(today(), 65))
		new = leases.renew(old.name, str(add_days(today(), 66)), str(add_days(today(), 430)))
		self.agreement(frappe.get_doc("Lease", new))
		leases.activate(new)
		frappe.db.set_value("Lease", old.name, "end_date", add_days(today(), -2))
		leases.daily()
		self.assertEqual(frappe.db.get_value("Lease", old.name, "status"), "Renewed")


class TestOccupancy(Base):
	def status(self):
		return occupancy.status_of(frappe.get_doc("Unit", self.unit.name))

	def test_the_unit_follows_its_leases(self):
		self.assertEqual(self.status(), occupancy.VACANT)
		doc = self.active(start=add_days(today(), 10), end=add_days(today(), 375))
		self.assertEqual(self.status(), occupancy.RESERVED)
		frappe.db.set_value("Lease", doc.name, {"start_date": add_days(today(), -10)})
		self.assertEqual(self.status(), occupancy.OCCUPIED)
		frappe.db.set_value("Lease", doc.name, "status", "Notice served")
		self.assertEqual(self.status(), occupancy.NOTICE)
		frappe.db.set_value("Lease", doc.name, {"status": "Expired", "end_date": add_days(today(), -1)})
		self.assertEqual(self.status(), occupancy.HOLDING)
		frappe.db.set_value("Lease", doc.name, "status", "Ended")
		self.assertEqual(self.status(), occupancy.VACANT)

	def test_an_unavailable_unit_stays_unavailable(self):
		self.active()
		u = frappe.get_doc("Unit", self.unit.name)
		u.unavailable, u.unavailable_reason, u.unavailable_from = 1, "repairs", add_days(today(), -1)
		self.assertEqual(occupancy.status_of(u), occupancy.UNAVAILABLE)


class TestDocuments(Base):
	def test_a_new_upload_of_the_same_type_supersedes_and_never_overwrites(self):
		doc = self.lease()
		first, second = self.agreement(doc), self.agreement(doc)
		self.assertEqual((first.version, second.version), (1, 2))
		self.assertEqual([frappe.db.get_value("Lease Document", n, "superseded") for n in (first.name, second.name)], [1, 0])
		other = frappe.get_doc({"doctype": "Lease Document", "lease": doc.name, "doc_type": "Deposit receipt", "file": "/private/files/r.pdf"}).insert(ignore_permissions=True)
		self.assertEqual(other.version, 1)  # versions are per type

	def test_a_document_must_be_a_private_file_and_a_signed_agreement_needs_its_date(self):
		doc = self.lease()
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc({"doctype": "Lease Document", "lease": doc.name, "doc_type": "Other", "file": "/files/public.pdf"}).insert(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc({"doctype": "Lease Document", "lease": doc.name, "doc_type": "Signed agreement", "file": "/private/files/a.pdf"}).insert(ignore_permissions=True)

	def test_a_stored_document_is_not_changed_or_deleted(self):
		doc = self.lease()
		stored = self.agreement(doc)
		stored.file = "/private/files/other.pdf"
		with self.assertRaises(frappe.ValidationError):
			stored.save(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc("Lease Document", stored.name, force=True)

	def test_a_renters_id_is_for_the_president_and_administrator_only(self):
		doc = self.lease()
		pid = frappe.get_doc({"doctype": "Lease Document", "lease": doc.name, "doc_type": "Renter ID", "file": "/private/files/id.jpg"}).insert(ignore_permissions=True)
		agreement = self.agreement(doc)
		seen = {}
		for role in ("Estate President", "Estate Administrator", "Estate Office", "Finance Office"):
			user = make_user(role)
			seen[role] = (frappe.has_permission("Lease Document", "read", pid, user=user), frappe.has_permission("Lease Document", "read", agreement, user=user))
		self.assertEqual(seen, {"Estate President": (True, True), "Estate Administrator": (True, True), "Estate Office": (False, True), "Finance Office": (False, True)})
		frappe.set_user(make_user("Estate Office"))
		listed = {d.name for d in frappe.get_list("Lease Document", filters={"lease": doc.name})}
		self.assertIn(agreement.name, listed)
		self.assertNotIn(pid.name, listed)  # not even in a list

	def test_the_documents_of_a_lease_where_rentals_are_off_are_hidden(self):
		doc = self.lease()
		self.agreement(doc)
		with patch("estate_ops.services.service_enabled", return_value=False), patch("estate_ops.services.any_enabled", return_value=False):
			frappe.set_user(make_user("Estate Administrator"))
			self.assertEqual(frappe.get_list("Lease Document", filters={"lease": doc.name}), [])


class TestTheFormButtons(IntegrationTestCase):
	"""R2a shipped the lease and review actions as server methods with no button on any form, so staff could not activate a lease. Every action has a button now."""

	def test_each_action_is_wired_to_a_button_and_each_script_is_hooked(self):
		import pathlib

		js = pathlib.Path(frappe.get_app_path("estate_ops", "public", "js"))
		lease, review, invite = (js / "lease.js").read_text(), (js / "renter_application.js").read_text(), (js / "renter_application_list.js").read_text()
		for method in ("activate", "change_terms", "renew", "set_dispute"):
			self.assertIn(f'"{method}"', lease)
			self.assertTrue(getattr(leases, method))
		for method in ("start_review", "decide", "view_id"):
			self.assertTrue(method in review)
		self.assertIn("estate_ops.rentals.applications.invite", invite)
		sales = (js / "sales_invoice_rent.js").read_text()
		self.assertIn("estate_ops.rentals.invoicing.waive_late_fee", sales)
		self.assertIn("public/js/sales_invoice_rent.js", frappe.get_hooks()["doctype_js"]["Sales Invoice"])
		hooks = frappe.get_hooks()
		self.assertIn("public/js/lease.js", hooks["doctype_js"]["Lease"])
		self.assertIn("public/js/renter_application.js", hooks["doctype_js"]["Renter Application"])
		self.assertIn("public/js/renter_application_list.js", hooks["doctype_list_js"]["Renter Application"])
