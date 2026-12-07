"""Ownership history on the Unit: written by code on every owner change, read-only for staff, backfilled from the record,
plus the two wording fixes that ride with it (access-hold-lifted free text, STATUS reply for a suspended account)."""

import secrets

import frappe
from frappe.utils import add_days, today

from estate_ops.access import hold
from estate_ops.patches import ownership_history_backfill as backfill
from estate_ops.portal import ownership
from estate_ops.portal.test_phase2 import Phase2Base, TestOwnershipChange
from estate_ops.utils.address import unit_address
from estate_ops.utils.estate_test_fixtures import make_customer
from estate_ops.whatsapp import commands, template_api


def rows(unit):
	return frappe.get_all("Unit Ownership History", filters={"parent": unit, "parenttype": "Unit"}, order_by="idx",
		fields=["owner_customer", "owner_contact", "from_date", "to_date", "start_unknown", "source", "source_request", "changed_by"])


class TestOwnershipHistory(Phase2Base):
	def submit(self, effective=0):
		return TestOwnershipChange.submit(self, effective)

	def other_customer(self):
		return make_customer(f"Buyer {secrets.token_hex(4)}").name

	def test_approval_closes_the_old_row_and_opens_the_new_one(self):
		name = self.submit()
		new_owner = ownership.approve(name)
		first, second = rows(self.unit.name)
		self.assertEqual((first.owner_customer, first.start_unknown, str(first.to_date)), (self.owner_customer.name, 1, today()))
		self.assertEqual((second.owner_customer, str(second.from_date), second.to_date, second.source, second.source_request),
			(new_owner, today(), None, "Ownership Change Request", name))
		self.assertEqual(len(rows(self.unit.name)), 2)

	def test_effective_date_is_the_start_of_the_new_owner(self):
		name = self.submit(effective=-3)
		ownership.approve(name)
		first, second = rows(self.unit.name)
		self.assertEqual(str(first.to_date), add_days(today(), -3))
		self.assertEqual(str(second.from_date), add_days(today(), -3))

	def test_a_direct_edit_is_one_row_and_a_plain_save_adds_none(self):
		buyer = self.other_customer()
		unit = frappe.get_doc("Unit", self.unit.name)
		unit.save(ignore_permissions=True)
		self.assertEqual(rows(unit.name), [])
		unit.owner_customer, unit.owner_contact = buyer, None
		unit.save(ignore_permissions=True)
		unit.save(ignore_permissions=True)
		first, second = rows(unit.name)
		self.assertEqual((first.owner_customer, first.start_unknown, second.owner_customer, second.source, second.to_date),
			(self.owner_customer.name, 1, buyer, "Direct edit", None))
		unit.owner_customer = self.owner_customer.name
		unit.save(ignore_permissions=True)
		self.assertEqual([r.owner_customer for r in rows(unit.name)], [self.owner_customer.name, buyer, self.owner_customer.name])
		self.assertEqual([bool(r.to_date) for r in rows(unit.name)], [True, True, False])

	def test_a_new_unit_with_an_owner_starts_with_one_row(self):
		unit = frappe.get_doc({"doctype": "Unit", "unit_name": f"Fresh {secrets.token_hex(4)}", "company": self.company,
			"building": self.unit.building, "unit_type": "Flat", "owner_customer": self.owner_customer.name}).insert(ignore_permissions=True)
		(only,) = rows(unit.name)
		self.assertEqual((only.owner_customer, only.source, only.to_date, str(only.from_date)),
			(self.owner_customer.name, "Unit created", None, today()))

	def test_staff_cannot_edit_the_table(self):
		ownership.approve(self.submit())
		before = rows(self.unit.name)
		unit = frappe.get_doc("Unit", self.unit.name)
		unit.ownership_history[0].owner_customer = self.other_customer()
		unit.ownership_history[1].to_date = today()
		unit.append("ownership_history", {"owner_customer": self.other_customer(), "source": "Direct edit"})
		unit.save(ignore_permissions=True)
		self.assertEqual(rows(self.unit.name), before)
		unit = frappe.get_doc("Unit", self.unit.name)
		unit.set("ownership_history", [])
		unit.save(ignore_permissions=True)
		self.assertEqual(rows(self.unit.name), before)

	def test_backfill_from_an_approved_request_and_a_direct_edit(self):
		buyer = self.other_customer()
		name = self.submit(effective=-2)
		new_owner = ownership.approve(name)
		frappe.db.delete("Unit Ownership History", {"parent": self.unit.name})
		unit = frappe.get_doc("Unit", self.unit.name)
		unit.add_comment("Info", f"Owner changed from {new_owner} to {buyer}.")
		frappe.db.set_value("Unit", unit.name, "owner_customer", buyer)
		backfill.execute([unit.name])
		first, second, third = rows(unit.name)
		self.assertEqual((first.owner_customer, first.start_unknown, str(first.to_date)), (self.owner_customer.name, 1, add_days(today(), -2)))
		self.assertEqual((second.owner_customer, str(second.from_date), str(second.to_date), second.source_request),
			(new_owner, add_days(today(), -2), today(), name))
		self.assertEqual((third.owner_customer, str(third.from_date), third.to_date, third.source), (buyer, today(), None, "Direct edit"))
		backfill.execute([unit.name])
		self.assertEqual(len(rows(unit.name)), 3)

	def test_backfill_without_a_record_makes_one_open_row_with_the_start_unknown(self):
		backfill.execute([self.unit.name])
		(only,) = rows(self.unit.name)
		self.assertEqual((only.owner_customer, only.start_unknown, only.from_date, only.to_date), (self.owner_customer.name, 1, None, None))

	def test_backfill_does_not_trust_a_record_that_ends_somewhere_else(self):
		unit = frappe.get_doc("Unit", self.unit.name)
		unit.add_comment("Info", f"Owner changed from {self.owner_customer.name} to {self.other_customer()}.")
		backfill.execute([unit.name])
		(only,) = rows(unit.name)
		self.assertEqual((only.owner_customer, only.start_unknown, only.to_date), (self.owner_customer.name, 1, None))


class TestFinalReleaseWording(Phase2Base):
	def test_hold_lifted_text_is_the_approved_template_with_two_parameters(self):
		record = frappe.get_doc({"doctype": "Access Hold", "unit": self.unit.name, "company": self.company})
		record.lifted_on = "2026-12-05 09:30:00"
		address = unit_address(self.unit.name)
		params, _subject, text = hold._messages("access_hold_lifted", address, record)
		self.assertEqual(params, [address, "5 Dec 2026"])
		body = next(t["body"] for t in template_api.TEMPLATES if t["key"] == "access_hold_lifted")
		self.assertEqual(text, body.replace("{{1}}", params[0]).replace("{{2}}", params[1]))

	def test_a_suspended_account_is_told_that_full_payment_restores_it(self):
		text = commands.STATUS_MESSAGES["Suspended"]
		self.assertIn("in full", text)
		self.assertNotIn("half", text)
