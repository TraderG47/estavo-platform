"""Gates (Physical / Virtual, default gates, server-side check) and the check-in notice to the code
issuer: one per use row, who gets it, free text vs template, retries, delivery statuses, reports."""

import json
from types import SimpleNamespace
from unittest import mock

import frappe
from frappe.utils import add_days, add_to_date, now_datetime, today

from estate_ops.access import checkin_notice, gate, gates, history, service
from estate_ops.access.test_access_codes import AccessTestBase
from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting
from estate_ops.utils.estate_test_fixtures import set_estate_setting


def new_gate(company, kind="Physical", active=1):
	name = f"{kind[:4]} {frappe.generate_hash(length=6)}"
	frappe.get_doc({"doctype": "Gate", "gate_name": name, "company": company, "gate_type": kind, "active": active}).insert(ignore_permissions=True)
	return name


class GateBase(AccessTestBase):
	def setUp(self):
		super().setUp()
		self.main = new_gate(self.company)
		self.back = new_gate(self.company)
		set_estate_setting(self, self.company, default_gate=self.main)
		self.guard = self._user("Security Gate")

	def _code(self, **kw):
		if kw.get("kind") == "Special":  # the issuer needs the Estate Administrator's special-code right
			frappe.db.set_value("Unit Occupant", {"parent": self.unit.name, "contact": self.primary.name}, "can_generate_special_codes", 1)
		return service.create_code(self.unit.name, kw.pop("visitor", "Tunde"), kw.pop("kind", "Standard"), kw.pop("minutes", 60), kw.pop("uses", 1), requested_by=kw.pop("requested_by", self.primary.name), **kw)

	def _check_in(self, code, headcount=1, gate_name=""):
		frappe.set_user(self.guard)
		try:
			with mock.patch("estate_ops.access.checkin_notice.enqueue"):
				return gate.check_in(code.code, headcount=headcount, gate=gate_name)
		finally:
			frappe.set_user("Administrator")

	def _use(self, code, i=-1):
		return frappe.get_doc("Access Code", code.name).uses[i]


class TestGates(GateBase):
	def test_valid_active_gate_is_recorded_without_a_fallback_note(self):
		code = self._code()
		r = self._check_in(code, gate_name=self.back)
		self.assertTrue(r["ok"])
		use = self._use(code)
		self.assertEqual((use.gate, use.gate_fallback, r["gate_note"]), (self.back, "", ""))

	def test_fallback_order_guard_default_then_estate_default_then_blank(self):
		frappe.db.set_value("User", self.guard, "default_gate", self.back)
		c1 = self._code()
		self.assertTrue(self._check_in(c1, gate_name="Nonsense Gate")["ok"])  # wrong gate never blocks
		use = self._use(c1)
		self.assertEqual(use.gate, self.back)  # the guard's own default beats the estate default
		self.assertIn("not an active gate", use.gate_fallback)
		self.assertEqual(use.gate_requested, "Nonsense Gate")

		frappe.db.set_value("User", self.guard, "default_gate", None)
		c2 = self._code()
		self._check_in(c2, gate_name="")  # missing
		self.assertEqual(self._use(c2).gate, self.main)
		self.assertIn("No gate was chosen", self._use(c2).gate_fallback)

		frappe.db.set_value("Estate Settings", self.company, "default_gate", None)
		c3 = self._code()
		r = self._check_in(c3, gate_name="")
		self.assertTrue(r["ok"])
		self.assertEqual(self._use(c3).gate or "", "")
		self.assertEqual(r["gate"], "the estate gate")
		self.assertIn("gate left blank", self._use(c3).gate_fallback)

	def test_inactive_and_foreign_gates_are_refused_and_fall_back(self):
		frappe.db.set_value("Gate", self.back, "active", 0)
		other_company = "Gate Other Co"
		if not frappe.db.exists("Company", other_company):
			frappe.get_doc({"doctype": "Company", "company_name": other_company, "default_currency": "NGN", "country": "Nigeria"}).insert(ignore_permissions=True)
		foreign = new_gate(other_company)
		for bad in (self.back, foreign):
			code = self._code()
			self.assertTrue(self._check_in(code, gate_name=bad)["ok"])
			self.assertEqual(self._use(code).gate, self.main)
			self.assertEqual(self._use(code).gate_requested, bad)

	def test_an_inactive_default_gate_is_not_used(self):
		frappe.db.set_value("Gate", self.main, "active", 0)
		code = self._code()
		self._check_in(code, gate_name="")
		self.assertEqual(self._use(code).gate or "", "")

	def test_virtual_gates_only_while_active_and_only_active_ones_are_listed(self):
		route = new_gate(self.company, "Virtual")
		listed = {g["name"]: g["type"] for g in gates.options_for(self.guard, self.company)["gates"]}
		self.assertEqual(listed[route], "Virtual")
		self.assertEqual(listed[self.main], "Physical")
		code = self._code()
		self._check_in(code, gate_name=route)
		self.assertEqual(self._use(code).gate, route)  # diversion on
		frappe.db.set_value("Gate", route, "active", 0)  # diversion over
		self.assertNotIn(route, [g["name"] for g in gates.options_for(self.guard, self.company)["gates"]])
		code2 = self._code()
		self._check_in(code2, gate_name=route)
		self.assertEqual(self._use(code2).gate, self.main)

	def test_picker_data_carries_the_preselect_sources(self):
		frappe.db.set_value("User", self.guard, "default_gate", self.back)
		o = gates.options_for(self.guard, self.company)
		self.assertEqual((o["guard_default"], o["estate_default"]), (self.back, self.main))

	def test_gate_options_endpoint_needs_the_gate_role(self):
		frappe.set_user(self._user("Estate Office"))
		self.assertIn("gates", gate.gate_options())  # allowed roles
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			gate.gate_options()

	def test_estate_manager_can_create_gates_and_seed_makes_main_and_back_only(self):
		from estate_ops.utils.role_users import as_user, make_user

		with as_user(make_user("Estate Administrator")):  # a real Estate Administrator, not Administrator
			self.assertTrue(frappe.has_permission("Gate", "create"))
			self.assertTrue(frappe.has_permission("Gate", "write"))
		with as_user(make_user("Security Gate")):
			self.assertFalse(frappe.has_permission("Gate", "create"))
		from estate_ops.patches import seed_gates

		for name in ("Main Gate", "Back Gate"):
			frappe.db.delete("Gate", {"name": name})
		before = set(frappe.get_all("Gate", pluck="name"))
		seed_gates.ensure_gates(self.company)
		seed_gates.ensure_gates(self.company)  # idempotent
		created = set(frappe.get_all("Gate", pluck="name")) - before
		self.assertEqual(created, {"Main Gate", "Back Gate"})
		self.assertEqual({g.gate_type for g in frappe.get_all("Gate", filters={"name": ["in", list(created)]}, fields=["gate_type"])}, {"Physical"})

	def test_default_gate_setting_and_user_field_exist(self):
		self.assertEqual(get_setting(self.company, "default_gate"), self.main)
		self.assertTrue(frappe.db.exists("Custom Field", "User-default_gate"))


class NoticeBase(GateBase):
	def setUp(self):
		super().setUp()
		self.sent = []
		self.counter = 0

		def text(to, body):
			self.counter += 1
			self.sent.append(("text", to, body))
			return {"messages": [{"id": f"wamid.T{self.counter}{frappe.generate_hash(length=6)}"}]}

		def template(to, name, params, **kw):
			self.counter += 1
			self.sent.append(("template", to, name, params))
			return {"messages": [{"id": f"wamid.P{self.counter}{frappe.generate_hash(length=6)}"}]}

		patcher = mock.patch.multiple("estate_ops.access.checkin_notice.client", send_text_message=mock.DEFAULT, send_template_message=mock.DEFAULT)
		self.mocks = patcher.start()
		self.addCleanup(patcher.stop)
		self.mocks["send_text_message"].side_effect = text
		self.mocks["send_template_message"].side_effect = template
		frappe.db.set_value("User", self.guard, {"first_name": "Musa", "last_name": "Abubakar"})

	def open_window(self):
		frappe.get_doc({"doctype": "WhatsApp Message Log", "message_id": frappe.generate_hash(length=12), "phone_number": "2348000000000",
			"contact": self.primary.name, "message_body": "codes"}).insert(ignore_permissions=True)

	def notify(self, code, i=-1):
		use = frappe.get_doc("Access Code", code.name).uses[i]
		checkin_notice.send_notice(code.name, use.name)
		return frappe.db.get_value("Access Code Use", use.name, ["issuer_notice_status", "issuer_notice_reason", "issuer_notice_attempts", "issuer_notice_message_id"], as_dict=True)


class TestCheckinNotice(NoticeBase):
	def test_standard_code_free_text_inside_the_window(self):
		self.open_window()
		code = self._code(visitor="Tunde")
		self._check_in(code, gate_name=self.back)
		out = self.notify(code)
		self.assertEqual(out.issuer_notice_status, "Sent")
		(kind, to, body), = self.sent
		self.assertEqual(kind, "text")
		for needle in ("Kingsbay Estate gate update", "*Tunde*", history.mask_code(code.code), f"*{self.back}*", "cleared by *Musa A.*", "This code is now used up.", "Reply CODES to see your active codes."):
			self.assertIn(needle, body)
		self.assertNotIn(self.unit.name, body)  # privacy: no unit address
		self.assertNotIn(code.code, body.replace(history.mask_code(code.code), ""))  # only the masked code

	def test_one_notice_per_use_row_even_after_a_retry_or_rerun(self):
		self.open_window()
		code = self._code()
		self._check_in(code)
		self.notify(code)
		self.notify(code)
		use = frappe.get_doc("Access Code", code.name).uses[-1]
		checkin_notice.send_notice(code.name, use.name, retry=True)
		self.assertEqual(len(self.sent), 1)
		self.assertEqual(frappe.db.count("Estate Notification Log", {"access_code_use": use.name, "status": "Sent"}), 1)

	def test_log_links_the_code_and_the_use_row(self):
		self.open_window()
		code = self._code()
		self._check_in(code)
		out = self.notify(code)
		use = frappe.get_doc("Access Code", code.name).uses[-1]
		log = frappe.get_doc("Estate Notification Log", {"access_code_use": use.name})
		self.assertEqual((log.access_code, log.template_key, log.status, log.contact, log.message_id), (code.name, "code_checkin", "Sent", self.primary.name, out.issuer_notice_message_id))

	def test_special_group_is_one_notice_with_the_headcount_then_used_up(self):
		self.open_window()
		code = self._code(visitor="Plumbers", kind="Special", minutes=3 * 1440, uses=4)
		self._check_in(code, headcount=3)
		self.notify(code, 0)
		self._check_in(code, headcount=1)
		self.notify(code, 1)
		first, second = self.sent[0][2], self.sent[1][2]
		self.assertEqual(len(self.sent), 2)
		self.assertIn("*Plumbers (3 people)*", first)
		self.assertIn("1 of 4 uses left, valid until", first)
		self.assertIn("*Plumbers (1 person)*", second)  # singular
		self.assertNotIn("(1 people)", second)
		self.assertIn("This code is now used up.", second)

	def test_outside_the_window_a_template_is_used_only_once_it_is_approved(self):
		code = self._code()
		self._check_in(code, gate_name=self.main)
		out = self.notify(code)  # no template name set yet
		self.assertEqual(out.issuer_notice_status, "Skipped")
		self.assertIn("visitor_pass_used template is not approved", out.issuer_notice_reason)
		self.assertEqual(self.sent, [])

	def test_standard_code_outside_the_window_goes_by_kingsbay_visitor_pass_used(self):
		set_estate_setting(self, self.company, wa_template_visitor_pass_used="kingsbay_visitor_pass_used")
		code = self._code(visitor="Ada")
		self._check_in(code, gate_name=self.main)
		self.assertEqual(self.notify(code).issuer_notice_status, "Sent")
		kind, _to, name, params = self.sent[0]
		self.assertEqual((kind, name), ("template", "kingsbay_visitor_pass_used"))
		self.assertEqual(params[:2], ["Ada", self.main])
		self.assertRegex(params[2], r"^\d{1,2} \w{3}, \d{1,2}:\d{2} (AM|PM)$")
		self.assertEqual(params[3], "Musa A.")
		self.assertEqual(len(params), 4)
		self.assertNotIn(history.mask_code(code.code), " ".join(params))  # no access code in a template

	def test_special_code_with_uses_left_goes_by_the_checkin_template_and_its_last_use_by_the_used_one(self):
		set_estate_setting(self, self.company, wa_template_visitor_pass_used="kingsbay_visitor_pass_used", wa_template_visitor_pass_checkin="kingsbay_visitor_pass_checkin")
		code = self._code(visitor="Plumbers", kind="Special", minutes=3 * 1440, uses=4)
		self._check_in(code, headcount=3, gate_name=self.main)
		self.notify(code, 0)
		kind, _to, name, params = self.sent[0]
		self.assertEqual(name, "kingsbay_visitor_pass_checkin")
		self.assertEqual((params[0], params[1], params[2], params[4], params[5]), ("Plumbers", "3 people", self.main, "Musa A.", "1 entry"))
		self.assertEqual(len(params), 6)
		self._check_in(code, headcount=1, gate_name=self.main)
		self.notify(code, 1)
		self.assertEqual(self.sent[1][2], "kingsbay_visitor_pass_used")  # the final use
		self.assertEqual(len(self.sent[1][3]), 4)

	def test_the_checkin_template_is_skipped_until_its_own_name_is_set(self):
		set_estate_setting(self, self.company, wa_template_visitor_pass_used="kingsbay_visitor_pass_used")
		code = self._code(visitor="Plumbers", kind="Special", minutes=3 * 1440, uses=4)
		self._check_in(code, headcount=2, gate_name=self.main)
		out = self.notify(code)
		self.assertEqual(out.issuer_notice_status, "Skipped")
		self.assertIn("visitor_pass_checkin template is not approved", out.issuer_notice_reason)

	def test_entries_text(self):
		self.assertEqual([checkin_notice.entries_text(n) for n in (1, 2, 5)], ["1 entry", "2 entries", "5 entries"])

	def test_template_wording_and_variables(self):
		from estate_ops.whatsapp.template_api import BY_KEY, TEMPLATES
		import re

		for old in ("code_checkin", "code_used", "code_checkin_special"):
			self.assertNotIn(old, BY_KEY)  # rejected by Meta, retired
		self.assertEqual(
			BY_KEY["visitor_pass_used"]["body"],
			"Update on the visitor pass you created for {{1}}: entry was confirmed at {{2}} on {{3}} by {{4}}. This pass has now expired.",
		)
		self.assertEqual(
			BY_KEY["visitor_pass_checkin"]["body"],
			"Update on the visitor pass you created for {{1}}: entry for {{2}} was confirmed at {{3}} on {{4}} by {{5}}. {{6}} left on this pass.",
		)
		for key, n in (("visitor_pass_used", 4), ("visitor_pass_checkin", 6)):
			d = BY_KEY[key]
			self.assertEqual(sorted(set(re.findall(r"\{\{(\d)\}\}", d["body"]))), [str(i) for i in range(1, n + 1)])
			self.assertEqual(len(d["samples"]), n)
			self.assertFalse(d["body"].rstrip(".").endswith("}}"))  # Meta: a body may not end with a variable
			self.assertNotIn("code", d["body"].lower())  # Meta read "access code" as an authentication passcode
		self.assertEqual({d["field"] for d in TEMPLATES if d["key"].startswith("visitor_pass")}, {"wa_template_visitor_pass_used", "wa_template_visitor_pass_checkin"})

	def test_retire_patch_removes_the_rejected_row_but_never_an_approved_one(self):
		from estate_ops.patches import retire_code_checkin_template as patch

		frappe.get_doc({"doctype": "WhatsApp Template Status", "template_key": "code_checkin", "template_name": "kingsbay_code_checkin", "version": 1, "status": "REJECTED"}).insert(ignore_permissions=True)
		patch.execute()
		self.assertFalse(frappe.db.exists("WhatsApp Template Status", "kingsbay_code_checkin"))
		frappe.get_doc({"doctype": "WhatsApp Template Status", "template_key": "code_checkin", "template_name": "kingsbay_code_checkin", "version": 1, "status": "APPROVED"}).insert(ignore_permissions=True)
		patch.execute()
		self.assertTrue(frappe.db.exists("WhatsApp Template Status", "kingsbay_code_checkin"))
		for key, name in (("code_used", "kingsbay_code_used"), ("code_checkin_special", "kingsbay_code_checkin_special")):
			frappe.get_doc({"doctype": "WhatsApp Template Status", "template_key": key, "template_name": name, "version": 1, "status": "REJECTED"}).insert(ignore_permissions=True)
		patch.execute()
		self.assertFalse(frappe.db.exists("WhatsApp Template Status", "kingsbay_code_used"))
		self.assertFalse(frappe.db.exists("WhatsApp Template Status", "kingsbay_code_checkin_special"))

	def test_people_text(self):
		self.assertEqual([checkin_notice.people_text(n) for n in (1, 2, 12)], ["1 person", "2 people", "12 people"])

	def test_standard_code_free_text_has_no_people_suffix(self):
		self.open_window()
		code = self._code(visitor="Tunde")
		self._check_in(code)
		self.notify(code)
		self.assertIn("*Tunde* was checked in", self.sent[0][2])

	def test_unknown_gate_reads_the_estate_gate(self):
		self.open_window()
		frappe.db.set_value("Estate Settings", self.company, "default_gate", None)
		code = self._code()
		self._check_in(code, gate_name="")
		self.notify(code)
		self.assertIn("*the estate gate*", self.sent[0][2])

	def test_skipped_when_the_issuer_is_no_longer_active(self):
		self.open_window()
		cases = {
			"removed": lambda: frappe.db.set_value("Unit Occupant", {"parent": self.unit.name, "contact": self.primary.name}, "active_to", add_days(today(), -1)),
			"moved out": lambda: frappe.db.set_value("Contact", self.primary.name, "estate_resident_status", "Former Resident"),
		}
		for label, undo in cases.items():
			code = self._code()
			self._check_in(code)
			undo()
			out = self.notify(code)
			self.assertEqual((out.issuer_notice_status, out.issuer_notice_reason), ("Skipped", "issuer no longer active"), label)
			frappe.db.set_value("Unit Occupant", {"parent": self.unit.name, "contact": self.primary.name}, "active_to", None)
			frappe.db.set_value("Contact", self.primary.name, "estate_resident_status", "Resident")
		self.assertEqual(self.sent, [])

	def test_skipped_when_the_issuer_is_unverified(self):
		self.open_window()
		code = self._code()
		self._check_in(code)
		frappe.db.set_value("Unit Occupant", {"parent": self.unit.name, "contact": self.primary.name}, "whatsapp_verified", 0)
		out = self.notify(code)
		self.assertEqual((out.issuer_notice_status, out.issuer_notice_reason), ("Skipped", "issuer not verified"))
		self.assertEqual(self.sent, [])

	def test_desk_issued_codes_send_nothing(self):
		code = service.create_code(self.unit.name, "Electrician", "Special", 1440, 2, issued_by="Administrator")
		self._check_in(code)
		out = self.notify(code)
		self.assertEqual((out.issuer_notice_status, out.issuer_notice_reason), ("Skipped", "desk-issued"))
		self.assertEqual(self.sent, [])
		self.assertEqual(frappe.db.get_value("Estate Notification Log", {"access_code": code.name}, "status"), "Skipped")

	def test_setting_off_sends_nothing(self):
		self.open_window()
		set_estate_setting(self, self.company, notify_issuer_on_checkin=0)
		code = self._code()
		self._check_in(code)
		out = self.notify(code)
		self.assertEqual(out.issuer_notice_status, "Skipped")
		self.assertEqual(self.sent, [])

	def test_default_is_on_and_not_held_by_the_notifications_master_switch(self):
		self.assertEqual(int(get_setting(self.company, "notify_issuer_on_checkin")), 1)
		set_estate_setting(self, self.company, notifications_enabled=0)
		self.open_window()
		code = self._code()
		self._check_in(code)
		self.assertEqual(self.notify(code).issuer_notice_status, "Sent")

	def test_check_in_queues_the_notice_after_commit_and_survives_a_queue_failure(self):
		code = self._code()
		frappe.set_user(self.guard)
		with mock.patch("estate_ops.access.checkin_notice.frappe.enqueue") as enq:
			self.assertTrue(gate.check_in(code.code)["ok"])
		kwargs = enq.call_args.kwargs
		self.assertTrue(kwargs["enqueue_after_commit"])
		self.assertEqual(kwargs["code_name"], code.name)
		code2 = self._code()
		with mock.patch("estate_ops.access.checkin_notice.frappe.enqueue", side_effect=RuntimeError("redis down")):
			self.assertTrue(gate.check_in(code2.code)["ok"])  # the entry still stands
		frappe.set_user("Administrator")
		self.assertEqual(frappe.get_doc("Access Code", code2.name).uses_count, 1)

	def test_a_send_failure_does_not_undo_the_check_in_and_is_retried_with_backoff(self):
		self.open_window()
		code = self._code()
		self._check_in(code)
		self.mocks["send_text_message"].side_effect = RuntimeError("meta down")
		out = self.notify(code)
		self.assertEqual((out.issuer_notice_status, out.issuer_notice_attempts), ("Failed", 1))
		self.assertEqual(frappe.get_doc("Access Code", code.name).uses_count, 1)
		use = frappe.get_doc("Access Code", code.name).uses[-1]
		retry = lambda: checkin_notice.retry_failed()
		retry()  # too soon: nothing
		self.assertEqual(self.mocks["send_text_message"].call_count, 1)
		for attempts, wait in ((1, 1), (2, 5), (3, 15)):
			frappe.db.set_value("Access Code Use", use.name, "issuer_notice_last_try", add_to_date(now_datetime(), minutes=-wait - 1))
			retry()
		row = frappe.db.get_value("Access Code Use", use.name, ["issuer_notice_status", "issuer_notice_attempts"], as_dict=True)
		self.assertEqual((row.issuer_notice_status, row.issuer_notice_attempts), ("Failed", 4))  # first try + 3 retries
		frappe.db.set_value("Access Code Use", use.name, "issuer_notice_last_try", add_to_date(now_datetime(), minutes=-60))
		retry()
		self.assertEqual(self.mocks["send_text_message"].call_count, 4)  # then it stays Failed

	def test_retry_succeeds_when_meta_comes_back(self):
		self.open_window()
		code = self._code()
		self._check_in(code)
		good = self.mocks["send_text_message"].side_effect
		self.mocks["send_text_message"].side_effect = RuntimeError("meta down")
		self.notify(code)
		use = frappe.get_doc("Access Code", code.name).uses[-1]
		self.mocks["send_text_message"].side_effect = good
		frappe.db.set_value("Access Code Use", use.name, "issuer_notice_last_try", add_to_date(now_datetime(), minutes=-2))
		checkin_notice.retry_failed()
		self.assertEqual(frappe.db.get_value("Access Code Use", use.name, "issuer_notice_status"), "Sent")
		self.assertEqual(len(self.sent), 1)

	def test_guard_label(self):
		self.assertEqual(gates.guard_label(self.guard), "Musa A.")
		frappe.db.set_value("User", self.guard, "last_name", "")
		self.assertEqual(gates.guard_label(self.guard), "Musa")


class TestDeliveryStatuses(NoticeBase):
	def _sent_notice(self):
		self.open_window()
		code = self._code()
		self._check_in(code)
		out = self.notify(code)
		use = frappe.get_doc("Access Code", code.name).uses[-1]
		return out.issuer_notice_message_id, use.name

	def _status(self, use_name):
		return frappe.db.get_value("Access Code Use", use_name, "issuer_notice_status")

	def test_sent_to_delivered_to_read_never_backwards(self):
		mid, use = self._sent_notice()
		self.assertFalse(checkin_notice.apply_delivery_status(mid, "sent"))  # duplicate of what we already have
		self.assertTrue(checkin_notice.apply_delivery_status(mid, "delivered"))
		self.assertEqual(self._status(use), "Delivered")
		self.assertTrue(checkin_notice.apply_delivery_status(mid, "read"))
		self.assertEqual(self._status(use), "Read")
		for late in ("delivered", "sent", "read", "failed"):
			self.assertFalse(checkin_notice.apply_delivery_status(mid, late))
		self.assertEqual(self._status(use), "Read")

	def test_failed_stays_failed_and_does_not_beat_delivered(self):
		mid, use = self._sent_notice()
		self.assertTrue(checkin_notice.apply_delivery_status(mid, "failed", "Undeliverable"))
		self.assertEqual(self._status(use), "Failed")
		for late in ("sent", "delivered", "read"):
			self.assertFalse(checkin_notice.apply_delivery_status(mid, late))
		self.assertEqual(self._status(use), "Failed")
		mid2, use2 = self._sent_notice()
		checkin_notice.apply_delivery_status(mid2, "delivered")
		self.assertFalse(checkin_notice.apply_delivery_status(mid2, "failed"))
		self.assertEqual(self._status(use2), "Delivered")

	def test_unknown_ids_and_odd_statuses_are_ignored(self):
		self.assertFalse(checkin_notice.apply_delivery_status("wamid.unknown", "read"))
		mid, use = self._sent_notice()
		self.assertFalse(checkin_notice.apply_delivery_status(mid, "deleted"))
		self.assertFalse(checkin_notice.apply_delivery_status("", "read"))
		self.assertEqual(self._status(use), "Sent")

	def test_a_provider_failure_is_not_retried_as_a_send_failure(self):
		mid, use = self._sent_notice()
		checkin_notice.apply_delivery_status(mid, "failed")
		frappe.db.set_value("Access Code Use", use, "issuer_notice_last_try", add_to_date(now_datetime(), minutes=-60))
		checkin_notice.retry_failed()
		self.assertEqual(len(self.sent), 1)

	def _post(self, payload, valid=True):
		from estate_ops.whatsapp import webhook

		raw = json.dumps(payload).encode()
		request = SimpleNamespace(method="POST", get_data=lambda cache=True: raw, headers={"X-Hub-Signature-256": "sha256=x"})
		with mock.patch.object(frappe.local, "request", request, create=True), mock.patch.object(webhook, "verify_webhook_signature", return_value=valid), mock.patch("frappe.enqueue") as enq:
			try:
				webhook.meta_webhook()
				return enq
			except frappe.PermissionError:
				return None

	def test_webhook_status_events_update_the_notice_and_never_reach_the_chat(self):
		mid, use = self._sent_notice()
		before = frappe.db.count("WhatsApp Message Log")
		payload = {"entry": [{"changes": [{"value": {"statuses": [{"id": mid, "status": "delivered"}, {"id": mid, "status": "delivered"}, {"id": mid, "status": "read"}]}}]}]}
		enq = self._post(payload)
		self.assertEqual(self._status(use), "Read")
		enq.assert_not_called()  # no reply to anyone
		self.assertEqual(frappe.db.count("WhatsApp Message Log"), before)

	def test_webhook_checks_the_signature_for_status_events_too(self):
		mid, use = self._sent_notice()
		payload = {"entry": [{"changes": [{"value": {"statuses": [{"id": mid, "status": "read"}]}}]}]}
		self.assertIsNone(self._post(payload, valid=False))
		self.assertEqual(self._status(use), "Sent")

	def test_messages_in_the_same_payload_still_work(self):
		mid, use = self._sent_notice()
		payload = {"entry": [{"changes": [{"value": {"statuses": [{"id": mid, "status": "delivered"}], "messages": []}}]}]}
		self._post(payload)
		self.assertEqual(self._status(use), "Delivered")


class TestNoticeReports(NoticeBase):
	def test_checkin_line_carries_the_guard_and_the_report_has_a_notice_column(self):
		self.open_window()
		code = self._code()
		self._check_in(code, gate_name=self.main)
		self.notify(code)
		desk = service.create_code(self.unit.name, "Plumber", "Special", 1440, 2, issued_by="Administrator")
		self._check_in(desk)
		self.notify(desk)
		rows = {r["name"]: r for r in history.collect(unit=self.unit.name)}
		self.assertTrue(history.checkin_lines(rows[code.name])[0].endswith(f"· {self.main} · 1 · Musa A."))
		self.assertEqual(history.notice_lines(rows[code.name]), ["Sent"])
		self.assertEqual(history.notice_lines(rows[desk.name]), ["Skipped (desk-issued)"])
		from estate_ops.estate_ops.report.access_code_history import access_code_history as report

		frappe.set_user("Administrator")
		columns, data, *_ = report.execute({"unit": self.unit.name})
		self.assertIn("Notice", [c["label"] for c in columns])
		self.assertEqual({d["name"]: d["notice_text"] for d in data}[desk.name], "Skipped (desk-issued)")

	def test_resident_pdf_header_and_lines_name_the_guard(self):
		code = self._code()
		self._check_in(code, gate_name=self.main)
		rows = history.collect(unit=self.unit.name)
		html = history.render_html(
			estate="E", unit="U", requester="R", scope="all", weeks=1,
			period_from=now_datetime(), period_to=now_datetime(), rows=rows,
		)
		self.assertIn("people &middot; guard", html)
		self.assertIn("Musa A.", html)
