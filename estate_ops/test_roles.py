"""Phase 1b (spec section 10): the estate role set, levels, who assigns whom, the Auditor, President approvals and the
Master user. One estate per site: a user of one estate not existing on another is checked across sites by
ops/check_stack.sh (sessions and users are per site database)."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops import approvals, master, roles
from estate_ops.portal import staff_access
from estate_ops.utils.estate_test_fixtures import make_company


def make_user(roles_, user_type="System User", company=None):
	email = f"r{frappe.generate_hash(length=8)}@example.com"
	doc = frappe.get_doc({"doctype": "User", "email": email, "first_name": email.split("@")[0], "send_welcome_email": 0,
	                      "user_type": user_type, "roles": [{"role": r} for r in roles_]})
	if roles.AUDITOR in roles_:  # an Auditor account always has its expiry date (auditor/setup.py)
		from estate_ops.auditor.setup import EXPIRY_FIELD

		doc.set(EXPIRY_FIELD, frappe.utils.add_days(frappe.utils.today(), 30))
	doc.flags.ignore_permissions = True
	doc.insert()
	if company:  # staff of this estate
		frappe.get_doc({"doctype": "User Permission", "user": email, "allow": "Company", "for_value": company,
		                "apply_to_all_doctypes": 1}).insert(ignore_permissions=True)
	return email


class RoleBase(IntegrationTestCase):
	def setUp(self):
		self.company = make_company()
		self.u = {r: make_user([r], "Website User" if r in (roles.GATE, roles.LANDLORD, roles.RESIDENT) else "System User", self.company)
		          for r in roles.ESTATE_ROLES}

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.flags.estavo_test_approvals = False
		frappe.db.rollback()


class TestLevels(RoleBase):
	def test_level_order(self):
		L = roles.LEVEL
		self.assertTrue(L[roles.MASTER] > L[roles.PRESIDENT] > L[roles.ADMIN] > L[roles.OFFICE] == L[roles.FINANCE]
		                > L[roles.AUDITOR] == L[roles.GATE] > L[roles.LANDLORD] == L[roles.RESIDENT])

	def test_assign_only_below_own_level(self):
		admin, president = self.u[roles.ADMIN], self.u[roles.PRESIDENT]
		for role in (roles.OFFICE, roles.FINANCE, roles.AUDITOR, roles.GATE):
			self.assertTrue(roles.may_assign(role, admin), role)
		for role in (roles.ADMIN, roles.PRESIDENT, roles.MASTER, roles.SYSTEM_MANAGER):
			self.assertFalse(roles.may_assign(role, admin), role)
		self.assertTrue(roles.may_assign(roles.ADMIN, president))
		for role in (roles.PRESIDENT, roles.MASTER, roles.SYSTEM_MANAGER):
			self.assertFalse(roles.may_assign(role, president), role)
		self.assertFalse(roles.may_assign(roles.GATE, self.u[roles.OFFICE]))


class TestStaffAccess(RoleBase):
	def test_admin_cannot_appoint_admin_or_above(self):
		target = make_user([roles.OFFICE], company=self.company)
		frappe.set_user(self.u[roles.ADMIN])
		for role in (roles.ADMIN, roles.PRESIDENT, roles.SYSTEM_MANAGER, roles.MASTER):
			with self.subTest(role=role), self.assertRaises(frappe.PermissionError):
				staff_access.grant_role(target, role, "test grant")
		staff_access.grant_role(target, roles.FINANCE, "test grant")
		self.assertIn(roles.FINANCE, roles.roles_of(target))

	def test_president_appoints_admin(self):
		target = make_user([roles.OFFICE], company=self.company)
		frappe.set_user(self.u[roles.PRESIDENT])
		staff_access.grant_role(target, roles.ADMIN, "test appointment")
		self.assertIn(roles.ADMIN, roles.roles_of(target))

	def test_admin_cannot_touch_president(self):
		frappe.set_user(self.u[roles.ADMIN])
		with self.assertRaises(frappe.PermissionError):
			staff_access.revoke_access(self.u[roles.PRESIDENT], "test revoke")

	def test_lower_roles_cannot_assign(self):
		target = make_user([roles.GATE], "Website User", self.company)
		for actor in (roles.OFFICE, roles.FINANCE, roles.AUDITOR):
			frappe.set_user(self.u[actor])
			with self.subTest(actor=actor), self.assertRaises(frappe.PermissionError):
				staff_access.grant_role(target, roles.GATE, "test grant")


class TestJobs(RoleBase):
	"""Each role can do its own job and is refused outside it (DocType permissions)."""

	def can(self, role, doctype, ptype):
		return frappe.has_permission(doctype, ptype, user=self.u[role])

	def test_office(self):
		self.assertTrue(self.can(roles.OFFICE, "Unit", "write"))
		self.assertFalse(self.can(roles.OFFICE, "Sales Invoice", "create"))
		self.assertFalse(self.can(roles.OFFICE, "Payment Entry", "create"))

	def test_finance(self):
		self.assertTrue(self.can(roles.FINANCE, "Sales Invoice", "create"))
		self.assertTrue(self.can(roles.FINANCE, "Payment Entry", "create"))
		self.assertFalse(self.can(roles.FINANCE, "Estate Settings", "write"))
		self.assertFalse(self.can(roles.FINANCE, "Unit", "create"))

	def test_admin(self):
		for dt in ("Unit", "Estate Settings", "Sales Invoice"):
			self.assertTrue(self.can(roles.ADMIN, dt, "write"), dt)

	def test_president_reads_but_does_not_operate(self):
		for dt in ("Unit", "Sales Invoice", "Payment Entry", "Estate Settings"):
			self.assertTrue(self.can(roles.PRESIDENT, dt, "read"), dt)
		for dt in ("Unit", "Sales Invoice", "Payment Entry"):
			self.assertFalse(self.can(roles.PRESIDENT, dt, "create"), dt)

	def test_auditor_reads_and_every_write_is_refused(self):
		perms = frappe.get_all("Custom DocPerm", filters={"role": roles.AUDITOR}, fields=["parent", "write", "create", "delete", "submit", "cancel", "amend"])
		self.assertTrue(perms, "the Auditor has read rules")
		for p in perms:
			self.assertFalse(any(p[k] for k in ("write", "create", "delete", "submit", "cancel", "amend")), p["parent"])
		self.assertTrue(self.can(roles.AUDITOR, "Unit", "read"))
		frappe.set_user(self.u[roles.AUDITOR])
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc({"doctype": "Building", "building_name": "Auditor Test", "company": self.company}).insert()

	def test_gate_and_portal_roles_have_no_desk_writes(self):
		for role in (roles.GATE, roles.LANDLORD, roles.RESIDENT):
			for dt in ("Unit", "Sales Invoice", "Estate Settings"):
				self.assertFalse(self.can(role, dt, "write"), (role, dt))


class TestApprovals(RoleBase):
	def setUp(self):
		super().setUp()
		frappe.flags.estavo_test_approvals = True
		if not frappe.db.exists("Estate Settings", self.company):
			frappe.get_doc({"doctype": "Estate Settings", "company": self.company}).insert(ignore_permissions=True)

	def fake_doc(self, name=None):
		"""A real, saved document for the request to refer to (its kind does not matter to the gate)."""
		return frappe.get_doc({"doctype": "Building", "building_name": f"Approval Test {frappe.generate_hash(length=6)}",
			"company": self.company, "building_type": "Standalone"}).insert(ignore_permissions=True)

	def test_above_threshold_waits_for_president(self):
		frappe.db.set_value("Estate Settings", self.company, "approval_threshold_write_off", 1000)
		doc = self.fake_doc()
		frappe.set_user(self.u[roles.FINANCE])
		approvals.gate_submit(doc, approvals.WRITE_OFF, 500, self.company, "small write-off")  # under: passes
		with self.assertRaises(approvals.SentForApproval):
			approvals.gate_submit(doc, approvals.WRITE_OFF, 5000, self.company, "big write-off")
		req = frappe.get_last_doc(approvals.DOCTYPE, filters={"reference_name": doc.name})
		self.assertEqual((req.status, req.requested_by), (approvals.PENDING, self.u[roles.FINANCE]))
		with self.assertRaises(frappe.PermissionError):  # not a President, and not their own to approve
			approvals.approve(req.name)
		frappe.set_user(self.u[roles.ADMIN])
		with self.assertRaises(frappe.PermissionError):
			approvals.approve(req.name)
		frappe.set_user(self.u[roles.PRESIDENT])
		self.assertEqual(approvals.approve(req.name, "ok"), approvals.APPROVED)
		frappe.set_user(self.u[roles.FINANCE])
		approvals.gate_submit(doc, approvals.WRITE_OFF, 5000, self.company, "big write-off")  # now passes
		self.assertEqual(frappe.db.get_value(approvals.DOCTYPE, req.name, "status"), approvals.APPLIED)

	def test_nobody_approves_their_own(self):
		president = make_user([roles.PRESIDENT, roles.FINANCE], company=self.company)
		frappe.set_user(president)
		with self.assertRaises(approvals.SentForApproval):
			approvals.gate_submit(doc := self.fake_doc(), approvals.REFUND, 10, self.company, "refund")
		req = frappe.get_last_doc(approvals.DOCTYPE, filters={"reference_name": doc.name})
		with self.assertRaises(frappe.PermissionError):
			approvals.approve(req.name)

	def settings_as(self, role, **values):
		"""Save Estate Settings as a user of the role (permissions off for the save itself; the approval gate is what is being tested)."""
		frappe.set_user(self.u[role])
		doc = frappe.get_doc("Estate Settings", self.company)
		doc.update(values)
		doc.flags.ignore_permissions = True
		doc.save()
		frappe.set_user("Administrator")
		return frappe.db.get_value("Estate Settings", self.company, list(values), as_dict=True)

	def test_loosening_the_approval_rules_waits_for_the_president_and_tightening_does_not(self):
		frappe.db.set_value("Estate Settings", self.company, {"approval_threshold_refund": 1000, "approval_threshold_waiver": 1000,
		                                                    "announcement_requires_approval": 1})
		# a higher limit and approval switched off loosen: held, the other change in the same save goes through
		got = self.settings_as(roles.ADMIN, approval_threshold_refund=50000, announcement_requires_approval=0, lawma_reminder_days=5)
		self.assertEqual((got.approval_threshold_refund, got.announcement_requires_approval, got.lawma_reminder_days), (1000, 1, 5))
		req = frappe.get_last_doc(approvals.DOCTYPE, filters={"kind": approvals.RULES, "status": approvals.PENDING})
		self.assertEqual(req.requested_by, self.u[roles.ADMIN])
		self.assertIn("Refunds above", req.summary)
		# a lower limit and approval switched on tighten: applied at once, no request
		before = frappe.db.count(approvals.DOCTYPE)
		got = self.settings_as(roles.ADMIN, approval_threshold_waiver=100, announcement_requires_approval=1)
		self.assertEqual((got.approval_threshold_waiver, got.announcement_requires_approval), (100, 1))
		self.assertEqual(frappe.db.count(approvals.DOCTYPE), before)
		# the President approves: only the held fields change
		frappe.set_user(self.u[roles.PRESIDENT])
		self.assertEqual(approvals.approve(req.name, "agreed"), approvals.APPLIED)
		frappe.set_user("Administrator")
		now = frappe.db.get_value("Estate Settings", self.company, ["approval_threshold_refund", "announcement_requires_approval", "approval_threshold_waiver"], as_dict=True)
		self.assertEqual((now.approval_threshold_refund, now.announcement_requires_approval, now.approval_threshold_waiver), (50000, 0, 100))

	def test_the_request_cannot_be_approved_by_the_person_who_made_it(self):
		frappe.db.set_value("Estate Settings", self.company, "approval_threshold_write_off", 0)
		president = make_user([roles.PRESIDENT, roles.ADMIN], company=self.company)
		frappe.set_user(president)
		doc = frappe.get_doc("Estate Settings", self.company)
		doc.approval_threshold_write_off = 9999
		doc.flags.ignore_permissions = True
		doc.save()
		frappe.set_user(president)
		req = frappe.get_last_doc(approvals.DOCTYPE, filters={"kind": approvals.RULES, "status": approvals.PENDING})
		with self.assertRaises(frappe.PermissionError):
			approvals.approve(req.name)

	def only_president(self, president):
		"""The estate has no President but this one (the test site may hold others)."""
		real = roles.users_with
		return patch.object(roles, "users_with", side_effect=lambda r, enabled_only=True: [president] if tuple(r) == (roles.PRESIDENT,) else real(r, enabled_only))

	def presidents_request(self, president):
		frappe.set_user(president)
		with self.assertRaises(approvals.SentForApproval):
			approvals.gate_submit(doc := self.fake_doc(), approvals.REFUND, 10, self.company, "refund")
		return frappe.get_last_doc(approvals.DOCTYPE, filters={"reference_name": doc.name})

	def test_the_only_presidents_own_request_can_be_approved_by_an_administrator_with_a_reason(self):
		president = make_user([roles.PRESIDENT], company=self.company)
		with self.only_president(president):
			req = self.presidents_request(president)
			frappe.set_user(self.u[roles.ADMIN])
			with self.assertRaises(frappe.ValidationError):  # a reason is required
				approvals.approve(req.name)
			before = frappe.db.count("Master Action Log")
			self.assertEqual(approvals.approve(req.name, "The President asked me to"), approvals.APPROVED)
		done = frappe.get_doc(approvals.DOCTYPE, req.name)
		self.assertEqual((done.decided_by, done.decided_as), (self.u[roles.ADMIN], approvals.ADMIN_BASIS))
		self.assertEqual(frappe.db.count("Master Action Log"), before + 1)
		frappe.set_user("Administrator")

	def test_with_a_second_president_the_administrator_may_not_and_the_second_president_may(self):
		first = make_user([roles.PRESIDENT], company=self.company)
		second = make_user([roles.PRESIDENT], company=self.company)
		with patch.object(roles, "users_with", side_effect=lambda r, enabled_only=True: [first, second] if tuple(r) == (roles.PRESIDENT,) else []):
			req = self.presidents_request(first)
			frappe.set_user(self.u[roles.ADMIN])
			with self.assertRaises(frappe.PermissionError):
				approvals.approve(req.name, "I will do it")
			frappe.set_user(second)
			self.assertEqual(approvals.approve(req.name, "agreed"), approvals.APPROVED)
		self.assertEqual(frappe.db.get_value(approvals.DOCTYPE, req.name, "decided_as"), approvals.PRESIDENT_BASIS)

	def test_one_person_holding_both_roles_never_approves_their_own(self):
		both = make_user([roles.PRESIDENT, roles.ADMIN], company=self.company)
		with self.only_president(both):
			req = self.presidents_request(both)
			frappe.set_user(both)
			with self.assertRaises(frappe.PermissionError):
				approvals.approve(req.name, "I approve my own")

	def test_an_administrators_own_request_is_not_approved_by_another_administrator(self):
		frappe.set_user(self.u[roles.FINANCE])
		doc = self.fake_doc()
		with self.assertRaises(approvals.SentForApproval):
			approvals.gate_submit(doc, approvals.REFUND, 10, self.company, "refund")
		req = frappe.get_last_doc(approvals.DOCTYPE, filters={"reference_name": doc.name})
		frappe.set_user(self.u[roles.ADMIN])
		with self.assertRaises(frappe.PermissionError):  # only a President's own request has the Administrator route
			approvals.approve(req.name, "reason given")

	def test_rejection_changes_nothing(self):
		frappe.set_user(self.u[roles.FINANCE])
		doc = self.fake_doc()
		with self.assertRaises(approvals.SentForApproval):
			approvals.gate_submit(doc, approvals.WAIVER, 10, self.company, "discount")
		req = frappe.get_last_doc(approvals.DOCTYPE, filters={"reference_name": doc.name})
		frappe.set_user(self.u[roles.PRESIDENT])
		approvals.reject(req.name, "not justified")
		frappe.set_user(self.u[roles.FINANCE])
		with self.assertRaises(approvals.SentForApproval):  # still refused; a new request is raised
			approvals.gate_submit(doc, approvals.WAIVER, 10, self.company, "discount")

	def item(self):
		from estate_ops.billing.setup import setup_billing

		setup_billing(self.company)
		item = frappe.get_all("Item", filters={"is_stock_item": 0}, pluck="name", limit=1)
		if not item:
			self.skipTest("no service Item on the test site")
		return item[0]

	def test_initial_setup_needs_no_approval_then_schedule_changes_wait(self):
		item = self.item()
		frappe.set_user(self.u[roles.ADMIN])
		settings = frappe.get_doc("Estate Settings", self.company)
		settings.set("default_charges", [])
		frappe.flags.estavo_test_approvals = False
		settings.save()  # (clear any rows; set-up below starts from none)
		frappe.flags.estavo_test_approvals = True
		settings = frappe.get_doc("Estate Settings", self.company)
		settings.append("default_charges", {"item": item, "amount": 5000, "unit_type": "Standalone"})
		settings.save()  # the first schedule at onboarding: no approval
		self.assertFalse(frappe.db.exists(approvals.DOCTYPE, {"kind": approvals.CHARGE, "company": self.company}))
		settings = frappe.get_doc("Estate Settings", self.company)
		settings.default_charges[0].amount = 12345
		with self.assertRaises(approvals.SentForApproval):
			settings.save()
		frappe.set_user("Administrator")
		self.assertEqual(frappe.get_doc("Estate Settings", self.company).default_charges[0].amount, 5000)
		req = frappe.get_last_doc(approvals.DOCTYPE, filters={"kind": approvals.CHARGE})
		frappe.set_user(self.u[roles.PRESIDENT])
		self.assertEqual(approvals.approve(req.name), approvals.APPLIED)
		frappe.set_user("Administrator")
		self.assertEqual(frappe.get_doc("Estate Settings", self.company).default_charges[0].amount, 12345)

	def test_unit_assignment_needs_no_approval_but_a_waiver_does(self):
		from estate_ops.utils.estate_test_fixtures import make_unit

		item = self.item()
		frappe.flags.estavo_test_approvals = False
		settings = frappe.get_doc("Estate Settings", self.company)
		settings.set("default_charges", [{"item": item, "amount": 5000, "unit_type": "Standalone"}])
		settings.save(ignore_permissions=True)
		unit = make_unit(self.company, unit_type="Standalone", building_type="Standalone")
		frappe.flags.estavo_test_approvals = True
		frappe.db.set_value("Estate Settings", self.company, "approval_threshold_waiver", 1000)
		frappe.set_user(self.u[roles.ADMIN])
		doc = frappe.get_doc("Unit", unit.name)
		doc.append("charge_settings", {"fee": item, "active": 1})  # assigned to the existing charge
		doc.save()
		doc = frappe.get_doc("Unit", unit.name)
		doc.charge_settings[0].amount_override = 4500  # 500 off: under the threshold
		doc.save()
		doc = frappe.get_doc("Unit", unit.name)
		doc.charge_settings[0].waive = 1  # the whole 5,000: above it
		with self.assertRaises(approvals.SentForApproval):
			doc.save()
		self.assertEqual(frappe.get_last_doc(approvals.DOCTYPE, filters={"reference_name": unit.name}).kind, approvals.WAIVER)
		doc = frappe.get_doc("Unit", unit.name)
		doc.charge_settings[0].amount_override = 9000  # above the schedule: a charge change, always
		with self.assertRaises(approvals.SentForApproval):
			doc.save()
		self.assertEqual(frappe.get_last_doc(approvals.DOCTYPE, filters={"reference_name": unit.name}).kind, approvals.CHARGE)

	def _unit_on_schedule(self, amount=5000):
		from estate_ops.utils.estate_test_fixtures import make_unit

		item = self.item()
		frappe.flags.estavo_test_approvals = False
		settings = frappe.get_doc("Estate Settings", self.company)
		settings.set("default_charges", [{"item": item, "amount": amount, "unit_type": "Standalone"}])
		settings.save(ignore_permissions=True)
		unit = make_unit(self.company, unit_type="Standalone", building_type="Standalone")
		frappe.flags.estavo_test_approvals = True
		return item, unit

	def requests_for(self, name):
		return frappe.db.count(approvals.DOCTYPE, {"reference_name": name})

	def test_assigning_moving_and_switching_charges_need_no_approval(self):
		item, unit = self._unit_on_schedule()
		frappe.db.set_value("Estate Settings", self.company, "approval_threshold_waiver", 0)  # strictest
		frappe.set_user(self.u[roles.ADMIN])
		doc = frappe.get_doc("Unit", unit.name)
		doc.append("charge_settings", {"fee": item, "active": 1, "billed_party": "Occupant"})
		doc.save()
		doc = frappe.get_doc("Unit", unit.name)
		doc.charge_settings[0].billed_party = "Owner"  # who pays
		doc.save()
		doc = frappe.get_doc("Unit", unit.name)
		doc.charge_settings[0].active = 0  # switched off
		doc.save()
		doc = frappe.get_doc("Unit", unit.name)
		doc.set("charge_settings", [])  # removed from the charge
		doc.save()
		self.assertEqual(self.requests_for(unit.name), 0)

	def test_a_new_units_first_charge_rows_are_set_up_not_a_waiver(self):
		from estate_ops.utils.estate_test_fixtures import make_unit

		item, _unit = self._unit_on_schedule()
		frappe.db.set_value("Estate Settings", self.company, "approval_threshold_waiver", 0)
		frappe.set_user(self.u[roles.ADMIN])
		unit = make_unit(self.company, unit_type="Standalone", building_type="Standalone",
		                 charge_settings=[{"fee": item, "active": 1, "amount_override": 4000}])
		self.assertEqual(self.requests_for(unit.name), 0)
		doc = frappe.get_doc("Unit", unit.name)
		doc.charge_settings[0].amount_override = 3000  # after set-up: a waiver again
		with self.assertRaises(approvals.SentForApproval):
			doc.save()

	def test_moving_a_unit_between_existing_schedules_needs_no_approval(self):
		from estate_ops.utils.estate_test_fixtures import make_unit

		item = self.item()
		frappe.flags.estavo_test_approvals = False
		settings = frappe.get_doc("Estate Settings", self.company)
		settings.set("default_charges", [{"item": item, "amount": 5000, "unit_type": "Flat"},
		                                 {"item": item, "amount": 7000, "unit_type": "Terrace unit"}])
		settings.save(ignore_permissions=True)
		unit = make_unit(self.company, unit_type="Flat", building_type="Compound (mixed)",
		                 charge_settings=[{"fee": item, "active": 1, "amount_override": 4500}])
		other = frappe.get_doc({"doctype": "Building", "building_name": f"Approval Move {frappe.generate_hash(length=6)}",
		                        "company": self.company, "building_type": "Compound (mixed)"}).insert(ignore_permissions=True)
		frappe.flags.estavo_test_approvals = True
		frappe.db.set_value("Estate Settings", self.company, "approval_threshold_waiver", 0)
		frappe.set_user(self.u[roles.OFFICE])
		doc = frappe.get_doc("Unit", unit.name)
		doc.unit_type = "Terrace unit"  # onto the other schedule row
		doc.save()
		doc = frappe.get_doc("Unit", unit.name)
		doc.building = other.name  # into another building
		doc.save()
		self.assertEqual(self.requests_for(unit.name), 0)

	def test_occupant_changes_need_no_approval(self):
		from frappe.utils import add_days, today

		from estate_ops.utils.estate_test_fixtures import make_contact, make_customer

		item, unit = self._unit_on_schedule()
		frappe.flags.estavo_test_approvals = False
		doc = frappe.get_doc("Unit", unit.name)
		doc.append("charge_settings", {"fee": item, "active": 1, "waive": 1})  # a unit with a charge setting already
		doc.save(ignore_permissions=True)
		customer = make_customer(f"Approval Household {frappe.generate_hash(length=6)}")
		people = {r: make_contact(f"Approval {r.title()}") for r in ("primary", "household", "staff")}
		frappe.flags.estavo_test_approvals = True
		frappe.db.set_value("Estate Settings", self.company, "approval_threshold_waiver", 0)
		frappe.set_user(self.u[roles.OFFICE])
		steps = [("move-in", "primary", "Primary Resident"), ("household", "household", "Household"), ("staff", "staff", "Staff")]
		for step, who, role in steps:
			with self.subTest(step=step):
				doc = frappe.get_doc("Unit", unit.name)
				doc.append("occupants", {"contact": people[who].name, "customer": customer.name, "role": role,
				                         "active_from": add_days(today(), -1)})
				doc.save()
		for step, role in (("staff leaves", "Staff"), ("household leaves", "Household"), ("move-out", "Primary Resident")):
			with self.subTest(step=step):
				doc = frappe.get_doc("Unit", unit.name)
				next(r for r in doc.occupants if r.role == role).active_to = today()
				doc.save()
		self.assertEqual(self.requests_for(unit.name), 0)

	def test_a_levy_always_waits(self):
		frappe.db.set_value("Estate Settings", self.company, "approval_threshold_waiver", 10**9)
		run = frappe.get_doc({"doctype": "Levy Run", "company": self.company, "levy": "Road repair", "amount": 1, "target": "All units",
		                      "billed_party": "Owner", "due_date": frappe.utils.today()})
		run.flags.ignore_links = True  # a draft to point the request at; no Item fixture needed
		run.insert(ignore_permissions=True, ignore_mandatory=True)  # (as Administrator: not itself held)
		frappe.set_user(self.u[roles.ADMIN])
		with self.assertRaises(approvals.SentForApproval):
			approvals.levy_run_check(run)
		req = frappe.get_last_doc(approvals.DOCTYPE, filters={"reference_name": run.name})
		self.assertEqual(req.kind, approvals.CHARGE)
		frappe.set_user(self.u[roles.PRESIDENT])
		approvals.approve(req.name)
		frappe.set_user(self.u[roles.ADMIN])
		approvals.levy_run_check(run)  # approved: the levy runs
		self.assertEqual(frappe.db.get_value(approvals.DOCTYPE, req.name, "status"), approvals.APPLIED)

	def test_requests_are_never_deleted(self):
		frappe.set_user(self.u[roles.FINANCE])
		with self.assertRaises(approvals.SentForApproval):
			approvals.gate_submit(doc := self.fake_doc(), approvals.REFUND, 10, self.company, "refund")
		frappe.set_user("Administrator")
		req = frappe.get_last_doc(approvals.DOCTYPE, filters={"reference_name": doc.name})
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc(approvals.DOCTYPE, req.name, ignore_permissions=True)


class TestMaster(IntegrationTestCase):
	def test_master_user_has_every_role_and_no_password(self):
		master.ensure_master_user()
		user_roles = set(frappe.get_roles(master.MASTER_USER))
		self.assertTrue({roles.MASTER, roles.SYSTEM_MANAGER, *roles.STAFF} <= user_roles)
		self.assertFalse(frappe.db.exists("__Auth", {"doctype": "User", "name": master.MASTER_USER, "fieldname": "password"}))

	def test_master_role_may_impersonate(self):
		master.ensure_master_user()
		self.assertTrue(frappe.has_permission("User", "impersonate", user=master.MASTER_USER))
		admin = make_user([roles.ADMIN])
		self.assertFalse(frappe.has_permission("User", "impersonate", user=admin))

	def _login_as(self, usr, path="/api/method/login", response=None, as_user=None):
		"""What refuse_protected_login does after Frappe's own login ran: (refused, response)."""
		from types import SimpleNamespace

		before = (getattr(frappe.local, "request", None), frappe.local.form_dict, frappe.local.response, frappe.session.user)
		frappe.local.request = SimpleNamespace(path=path)
		frappe.local.form_dict = frappe._dict(cmd="login", usr=usr, pwd="right-or-wrong")
		frappe.local.response = frappe._dict(response or {})
		try:
			try:
				master.refuse_protected_login()
				return False, frappe.local.response
			except frappe.AuthenticationError:
				return True, frappe.local.response
		finally:
			frappe.local.request, frappe.local.form_dict, frappe.local.response = before[:3]
			frappe.set_user(before[3])

	def test_a_password_login_as_administrator_or_the_master_ends_like_an_unknown_users(self):
		"""Frappe has already run the login (2FA would tell a right password from a wrong one); the guard undoes it and
		answers exactly as for an unknown user."""
		master.ensure_master_user()
		admin_email = frappe.db.get_value("User", "Administrator", "email")
		unknown = self._login_as("nobody-at-all@example.com")
		self.assertEqual(unknown, (False, {}))  # not a protected user: the guard does nothing
		for usr in ("Administrator", "administrator", " Administrator ", master.MASTER_USER, admin_email):
			if not usr:
				continue
			with self.subTest(usr=usr):
				for suffix in master.TWO_FACTOR_CACHE:
					frappe.cache.set_value(f"tmp123{suffix}", "x")
				refused, response = self._login_as(usr, response={"verification": {"method": "Email"}, "tmp_id": "tmp123"})
				self.assertTrue(refused)
				self.assertEqual(dict(response), {"message": "Invalid login credentials"})  # no verification, no tmp_id
				for suffix in master.TWO_FACTOR_CACHE:
					self.assertIsNone(frappe.cache.get_value(f"tmp123{suffix}"), suffix)  # the OTP step cannot be finished
		staff = make_user([roles.ADMIN])
		self.assertEqual(self._login_as(staff, response={"message": "Logged In"}), (False, {"message": "Logged In"}))
		self.assertFalse(frappe.db.exists("User", master.LOGIN_AS_NOBODY))

	def test_the_first_guard_refuses_before_the_password_is_checked(self):
		"""LoginManager.authenticate refuses Administrator and the Master over HTTP before looking at the password."""
		from types import SimpleNamespace

		from frappe.auth import LoginManager

		master.ensure_master_user()
		self.assertTrue(getattr(LoginManager.authenticate, master._GUARD_MARK, False))  # installed on import
		manager = LoginManager.__new__(LoginManager)
		before = (getattr(frappe.local, "request", None), frappe.local.form_dict, frappe.local.response)
		frappe.local.request = SimpleNamespace(path="/api/method/login")
		frappe.local.form_dict = frappe._dict(cmd="login")
		frappe.local.response = frappe._dict()
		checked = []
		try:
			with patch("frappe.core.doctype.user.user.User.find_by_credentials", side_effect=lambda *a, **k: checked.append(a)):
				for usr in ("Administrator", " administrator", master.MASTER_USER):
					with self.subTest(usr=usr), self.assertRaises(frappe.AuthenticationError):
						manager.authenticate(usr, "the-right-password-or-not")
					self.assertEqual(frappe.local.response.get("message"), "Invalid login credentials")
				self.assertEqual(checked, [])  # the password was never looked at
				with self.assertRaises(frappe.AuthenticationError):  # an unknown user: Frappe's own path
					manager.authenticate("nobody-at-all@example.com", "x")
				self.assertEqual(len(checked), 1)
		finally:
			frappe.local.request, frappe.local.form_dict, frappe.local.response = before

	def test_onboarding_with_a_reset_link_sends_nothing_and_sets_no_password(self):
		from frappe.utils.password import get_decrypted_password

		from estate_ops import onboarding_people

		email = f"onboard-{frappe.generate_hash(length=6)}@example.com"
		with patch("frappe.core.doctype.user.user.User.send_welcome_mail_to_user") as welcome, \
				patch("frappe.core.doctype.user.user.User.password_reset_mail") as reset_mail:
			out = onboarding_people.create(roles.ADMIN, email, "Test Person", additional=1, reset_link=1)
		self.assertTrue(out["created"])
		self.assertIn(roles.ADMIN, out["roles"])
		self.assertIn("/update-password?key=", out["reset_link"])
		welcome.assert_not_called()
		reset_mail.assert_not_called()
		self.assertIsNone(get_decrypted_password("User", email, "password", raise_exception=False))  # no password set
		self.assertTrue(frappe.db.get_value("User", email, "reset_password_key"))  # the link's key, usable once
		with patch("frappe.core.doctype.user.user.User.password_reset_mail") as reset_mail:
			again = onboarding_people.reset_link(email)
		reset_mail.assert_not_called()
		self.assertNotEqual(again["reset_link"], out["reset_link"])  # a fresh key; the old link no longer works
		for protected in ("Administrator", master.MASTER_USER):
			with self.subTest(protected=protected), self.assertRaises(frappe.ValidationError):
				onboarding_people.reset_link(protected)

	def test_hidden_from_estate_users(self):
		master.ensure_master_user()
		frappe.set_user(make_user([roles.ADMIN]))
		try:
			self.assertNotIn(master.MASTER_USER, frappe.get_list("User", pluck="name"))
		finally:
			frappe.set_user("Administrator")
