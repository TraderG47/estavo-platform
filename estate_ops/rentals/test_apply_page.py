"""Rent module R2b-2: the registration page and the owner's screen (the logic behind the pages; the templates are looked at by the clickthrough)."""
from unittest.mock import patch

import frappe

from estate_ops.rentals import apply_page
from estate_ops.rentals import applications as apps
from estate_ops.rentals.test_applications import CONSENTS, PNG, Base
from estate_ops.utils.estate_test_fixtures import set_estate_setting
from estate_ops.utils.role_users import make_user


class TestThePage(Base):
	def post(self, action, **form):
		with patch.object(frappe, "form_dict", frappe._dict(form)):
			apply_page.act(self.token, action)
		return frappe.local.response.get("location"), apply_page.take_flash(self.token)

	def test_a_wrong_link_shows_nothing_about_why(self):
		self.assertEqual(apply_page.state("nonsense"), {"ok": False})
		self.assertEqual(apply_page.state(None), {"ok": False})

	def test_the_page_moves_from_code_to_details_to_done(self):
		self.invited()
		self.assertEqual(apply_page.state(self.token)["stage"], "code")
		with patch.object(apps, "deliver_code") as sent:
			where, flash = self.post("send_code")
		self.assertEqual((where, bool(sent.call_count)), (f"/rent-apply/{self.token}", True))
		self.assertIn("sent a code", flash)
		code = self.code()
		self.assertEqual(self.post("verify", code=code)[1], None)
		self.assertEqual(apply_page.state(self.token)["stage"], "details")
		apps.add_id_file(self.token, "Front", "id.png", PNG)
		form = dict(self.data(), consent_tenancy=1, consent_nin=1, consent_contact=1)
		self.assertIsNone(self.post("submit", **form)[1])
		page = apply_page.state(self.token)
		self.assertEqual(page["stage"], "done")
		self.assertTrue(page["reference"].startswith("APP-"))

	def test_a_wrong_code_or_a_missing_consent_comes_back_as_a_plain_line_not_an_error(self):
		self.verified()
		self.assertIn("details", apply_page.state(self.token)["stage"])
		apps.add_id_file(self.token, "Front", "id.png", PNG)
		_where, flash = self.post("submit", **dict(self.data(), consent_tenancy=1))  # NIN consent missing
		self.assertIn("NIN verification", flash)
		self.assertEqual(apply_page.state(self.token)["stage"], "details")

	def test_an_unknown_action_is_refused_plainly(self):
		self.invited()
		self.assertTrue(self.post("delete everything")[1])

	def test_the_page_state_carries_no_secret(self):
		self.verified()
		text = repr(apply_page.state(self.token))
		for secret in ("invite_hash", "otp", "12345678901"):
			self.assertNotIn(secret, text)

	def test_the_guarantor_line_follows_the_estate_setting(self):
		self.invited()
		self.assertTrue(apply_page.state(self.token)["guarantor_required"])
		set_estate_setting(self, self.company, renter_guarantor_required=0)
		self.assertFalse(apply_page.state(self.token)["guarantor_required"])

	def test_the_privacy_notice_names_the_controller_the_processor_and_the_retention(self):
		self.invited()
		text = " ".join(t for _h, t in apply_page.state(self.token)["privacy"])
		for needle in ("data controller", "Flexsource", "processor", "90 days", "12 months", "Nigeria Data Protection Commission"):
			self.assertIn(needle, text)


class TestTheOwnersScreen(Base):
	def test_only_the_primary_owner_sees_the_applicants_waiting_for_them(self):
		app = self.submitted()
		frappe.set_user(self.office)
		apps.start_review(app.name)
		apps.decide(app.name, "Approve", "")
		frappe.set_user("Administrator")
		owner_customer = frappe.get_doc({"doctype": "Customer", "customer_name": f"Screen Owner {frappe.generate_hash(length=5)}", "customer_type": "Individual"}).insert(ignore_permissions=True)
		building = frappe.get_doc("Building", frappe.db.get_value("Unit", self.unit.name, "building"))
		building.append("owners", {"owner_party": owner_customer.name, "share_percent": 100, "role": "primary", "start_date": "2020-01-01"})
		building.save(ignore_permissions=True)
		owner = make_user("Landlord")
		contact = frappe.get_doc("Contact", frappe.db.get_value("Contact", {"user": owner}))
		contact.append("links", {"link_doctype": "Customer", "link_name": owner_customer.name})
		contact.save(ignore_permissions=True)
		other = make_user("Landlord")
		self.assertEqual([r["name"] for r in apply_page.waiting_for(owner)], [app.name])
		self.assertEqual(apply_page.waiting_for(other), [])
		row = apply_page.waiting_for(owner)[0]
		for hidden in ("phone", "email", "address", "date_of_birth", "nin_last4", "id_type"):
			self.assertNotIn(hidden, row, f"the owner's screen must not carry {hidden}")
		frappe.set_user(owner)
		apply_page.owner_act(app.name, "Approve", "")
		self.assertEqual(frappe.db.get_value(apps.APP, app.name, "status"), "Approved")

	def test_a_refusal_comes_back_as_a_line_on_the_page(self):
		app = self.submitted()
		frappe.set_user(make_user("Landlord"))
		apply_page.owner_act(app.name, "Approve", "")
		self.assertTrue(frappe.cache.get_value(f"rent_owner_flash:{frappe.session.user}"))
		self.assertEqual(frappe.local.response["location"], "/my-estate/applications")


class TestThePagesRenderThroughFrappe(Base):
	"""The template and its route are served by Frappe's own renderer, not just their logic (a page named in a way Frappe cannot find answered 500 on the live site)."""

	def render(self, path, user="Guest"):
		from werkzeug.test import EnvironBuilder
		from werkzeug.wrappers import Request

		from frappe.website.serve import get_response

		frappe.set_user(user)
		frappe.local.request = Request(EnvironBuilder(path=path).get_environ())
		frappe.local.form_dict = frappe._dict()
		frappe.local.response = frappe._dict()
		response = get_response(path)
		return response.status_code, response.get_data(as_text=True)

	def test_a_wrong_link_renders_the_plain_page(self):
		status, body = self.render("/rent-apply/nonsense")
		self.assertIn(status, (200, 404))
		self.assertIn("This link is not valid", body)

	def test_a_good_link_renders_the_code_step_then_the_details_form(self):
		self.invited()
		status, body = self.render(f"/rent-apply/{self.token}")
		self.assertEqual(status, 200)
		self.assertIn("Send me a code", body)
		apps.verify_code(self.token, self.code())
		_status, body = self.render(f"/rent-apply/{self.token}")
		self.assertIn("How your information is used", body)
		self.assertNotIn(self.token + "<", body.replace('value="' + self.token + '"', ""))  # the token appears only in the forms' hidden fields

	def test_the_owners_screen_renders_for_a_landlord_with_nobody_waiting(self):
		status, body = self.render("/my-estate/applications", user=make_user("Landlord"))
		self.assertEqual(status, 200)
		self.assertIn("Nobody is waiting for your agreement", body)
