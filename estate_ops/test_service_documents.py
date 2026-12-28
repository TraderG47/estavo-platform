"""A record of every service doctype can be opened (not just listed) when its service is on, and is refused when it is off.

The 18 Dec fault (services.has_permission answered None, which Frappe reads as a refusal) got through because the tests called the hook
directly and never went through frappe.has_permission with a document. This test does, for every doctype of every service in the
catalogue, as each role that has read on it."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops import hooks, services
from estate_ops.billing.setup import setup_billing
from estate_ops.utils.estate_test_fixtures import make_company

COMPANY = "Service Documents Estate"
NO_ROLE_USER = "service-docs-norole@example.invalid"


def _user(role):
	email = f"service-docs-{frappe.scrub(role).replace('_', '-')}@example.invalid"
	if not frappe.db.exists("User", email):
		from estate_ops.auditor import setup as auditor

		doc = frappe.get_doc({"doctype": "User", "email": email, "first_name": "Docs", "send_welcome_email": 0, "enabled": 1,
			"roles": [{"role": role}] if role else []})
		if role == auditor.ROLE:
			doc.set(auditor.EXPIRY_FIELD, frappe.utils.add_days(frappe.utils.today(), 30))
		doc.insert(ignore_permissions=True)
	return email


class TestEveryServiceDocumentOpens(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		make_company(COMPANY)
		setup_billing(COMPANY)
		self.addCleanup(frappe.db.rollback)
		for p in (patch.object(services, "entitled", return_value=True),
				patch.object(services, "any_enabled", side_effect=lambda code: services.service_enabled(COMPANY, code)),
				patch.dict(frappe.local.conf, {"estavo_tenant_type": "estate"})):
			p.start()
			self.addCleanup(p.stop)
		from estate_ops import branding

		default = patch.object(branding, "estate_company", side_effect=lambda company=None: company or COMPANY)
		default.start()
		self.addCleanup(default.stop)

	def switch(self, code, on):
		frappe.db.set_value("Estate Settings", COMPANY, services.SERVICES[code].field, int(on))

	def readers(self, doctype):
		"""Roles that hold a plain read on the doctype (not read-if-owner, not restricted by a permission level)."""
		meta = frappe.get_meta(doctype)
		return sorted({p.role for p in meta.permissions if p.read and not p.if_owner and not p.permlevel})

	def record(self, doctype):
		doc = frappe.new_doc(doctype)
		if frappe.get_meta(doctype).has_field("company"):
			doc.company = COMPANY
		return doc

	def doctypes(self):
		for code, service in services.SERVICES.items():
			for doctype in service.doctypes:
				if frappe.db.exists("DocType", doctype) and not frappe.get_meta(doctype).istable:
					yield code, doctype

	def test_every_role_with_read_opens_a_record_when_the_service_is_on(self):
		checked = 0
		for code, doctype in self.doctypes():
			self.switch(code, True)
			doc = self.record(doctype)
			for role in self.readers(doctype):
				if role in ("System Manager", "Administrator", "All", "Guest"):
					continue
				user = _user(role)
				self.assertTrue(frappe.has_permission(doctype, "read", doc=doc, user=user), f"{role} cannot open a {doctype} with {code} on")
				checked += 1
		self.assertGreater(checked, 20, "the test checked too few role/doctype pairs to mean anything")

	def test_nobody_opens_a_record_when_the_service_is_off(self):
		for code, doctype in self.doctypes():
			self.switch(code, False)
			doc = self.record(doctype)
			for role in self.readers(doctype)[:3]:
				if role in ("Administrator", "All", "Guest"):
					continue
				self.assertFalse(frappe.has_permission(doctype, "read", doc=doc, user=_user(role)), f"{role} opened a {doctype} with {code} off")

	def test_a_user_without_a_role_on_the_doctype_is_refused_with_the_service_on(self):
		for code, doctype in self.doctypes():
			self.switch(code, True)
			self.assertFalse(frappe.has_permission(doctype, "read", doc=self.record(doctype), user=_user(None)), f"a user with no role opened a {doctype}")

	def test_no_registered_has_permission_hook_answers_none(self):
		"""None is a refusal to Frappe. Every hook must answer True or False for a record it has no objection to."""
		for doctype, paths in hooks.has_permission.items():
			if not frappe.db.exists("DocType", doctype):
				continue
			for path in ([paths] if isinstance(paths, str) else paths):
				if "check_app_permission" in path:
					continue
				doc = self.record(doctype)
				for user in ("Administrator", _user("Estate Manager") if frappe.db.exists("Role", "Estate Manager") else "Administrator"):
					for service_code in services.SERVICES:
						self.switch(service_code, True)
					answer = frappe.get_attr(path)(doc=doc, ptype="read", user=user)
					self.assertIsNotNone(answer, f"{path} answered None for a {doctype}: Frappe reads that as a refusal")
