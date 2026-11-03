import frappe
from frappe import _
from frappe.model.document import Document

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting


class Unit(Document):
	def validate(self):
		self.apply_owner_defaults()
		self.validate_access_code_requester_limit()
		self.validate_special_code_rights()
		self.stamp_whatsapp_verification()

	def apply_owner_defaults(self):
		if not self.owner_customer and self.building:
			self.owner_customer = frappe.db.get_value("Building", self.building, "owner_customer")
		if self.owner_occupied:
			self.occupant = self.owner_customer

	def validate_access_code_requester_limit(self):
		limit = get_setting(self.company, "max_code_requesters_per_unit")
		requesters = [row for row in self.occupants if row.can_generate_codes]
		if len(requesters) > limit:
			frappe.throw(
				_(
					"This household already has {0} authorised users. Remove one first"
				).format(limit)
			)

	def validate_special_code_rights(self):
		is_manager = "Estate Manager" in frappe.get_roles() or frappe.session.user == "Administrator"
		before = self.get_doc_before_save()
		previous = (
			{row.name: row.can_generate_special_codes for row in before.occupants}
			if before
			else {}
		)

		for row in self.occupants:
			was_set = previous.get(row.name, 0)
			if row.can_generate_special_codes and not was_set:
				if not is_manager:
					frappe.throw(
						_("Only an Estate Manager can grant special-code rights."),
						frappe.PermissionError,
					)
				row.special_codes_granted_by = frappe.session.user
				row.special_codes_granted_on = frappe.utils.now_datetime()
			elif not row.can_generate_special_codes and was_set:
				row.special_codes_granted_by = None
				row.special_codes_granted_on = None
				# Cancelling their active Special codes happens here once
				# the Access Code doctype exists (Phase 3) — no-op for now.

	def stamp_whatsapp_verification(self):
		"""Stamps whatsapp_verified_on the moment whatsapp_verified turns on,
		regardless of whether that happened via the WhatsApp YES
		self-confirmation (whatsapp/verification.py sets the checkbox and
		saves) or an office staffer ticking it by hand in the desk — single
		place, so neither path can drift out of sync with the other."""
		before = self.get_doc_before_save()
		previous = (
			{row.name: row.whatsapp_verified for row in before.occupants} if before else {}
		)
		for row in self.occupants:
			was_set = previous.get(row.name, 0)
			if row.whatsapp_verified and not was_set:
				row.whatsapp_verified_on = frappe.utils.now_datetime()
			elif not row.whatsapp_verified and was_set:
				row.whatsapp_verified_on = None

	def on_update(self):
		from estate_ops.portal.website_users import sync_verified_occupants

		sync_verified_occupants(self)
