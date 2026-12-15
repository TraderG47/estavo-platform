import re

import frappe
from frappe import _
from frappe.utils import flt
from frappe.model.document import Document

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting


def is_active_row(row) -> bool:
	"""A Unit Occupant row that is current today (started, not ended)."""
	today_ = frappe.utils.today()
	return (not row.active_from or str(row.active_from) <= today_) and (not row.active_to or str(row.active_to) >= today_)


class Unit(Document):
	def validate(self):
		from estate_ops.portal import ownership_history
		from estate_ops.utils import ownership

		ownership_history.protect(self)
		ownership.check_unit(self)
		self.apply_owner_defaults()
		self.sync_primary_resident()
		self.apply_short_let()
		self.apply_vacant_charge()
		self.apply_occupancy_derived_fields()
		self.validate_naming()
		self.validate_plot()
		self.validate_willcrown_numbering()
		self.refuse_role_changes_by_import()
		self.validate_deputy()
		self.validate_access_code_requester_limit()
		self.validate_special_code_rights()
		self.stamp_whatsapp_verification()
		self.stamp_charge_settings()
		self.guard_self_dealing()
		ownership_history.record(self)

	def apply_short_let(self):
		from estate_ops.portal import shortlet

		shortlet.apply_rules(self)

	def apply_vacant_charge(self):
		"""The monthly "Vacant charge to owner" (spec §8, decision 41): set or changed only by the Estate Manager, Estate
		President or System Manager, always with a reason, and every change is written to the log (who, when, old, new, reason).
		The log rows cannot be edited by hand."""
		before = self.get_doc_before_save()
		old_amount = flt(before.vacant_charge) if before else 0
		old_note = (before.vacant_charge_note or "").strip() if before else ""
		kept = [r.as_dict() for r in before.vacant_charge_log] if before else []
		self.set("vacant_charge_log", [{k: v for k, v in r.items() if k in ("changed_on", "changed_by", "old_amount", "new_amount", "reason")} for r in kept])
		amount, note = flt(self.vacant_charge), (self.vacant_charge_note or "").strip()
		if amount < 0:
			frappe.throw(_("The vacant charge cannot be negative."))
		if amount == old_amount and note == old_note:
			return
		if not ({"Estate Manager", "Estate President", "System Manager"} & set(frappe.get_roles())):
			frappe.throw(_("Only the Estate Manager, Estate President or System Manager can set the vacant charge."), frappe.PermissionError)
		if self.unit_type == "Plot" and amount:
			frappe.throw(_("A plot has no vacant charge."))
		if amount != old_amount:
			if not note or note == old_note:
				frappe.throw(_("Give the reason for this change to the vacant charge."))
			self.append("vacant_charge_log", {"changed_on": frappe.utils.now_datetime(), "changed_by": frappe.session.user, "old_amount": old_amount, "new_amount": amount, "reason": note})

	def validate_naming(self):
		"""New units of a KBH or WCB building: the building code, then "-" and the label's code, with no zero-padding."""
		building, name = self.building or "", self.unit_name or self.name or ""
		if not self.is_new() or not building.startswith(("KBH", "WCB")):
			return
		rest = name[len(building):] if name.startswith(building) else None
		if rest is None or (rest and (not rest.startswith("-") or re.search(r"-0\d", rest))):
			frappe.throw(_("Name this unit {0} or {0}-UNT-2, -FLAT-4 and so on: no leading zeros.").format(building))

	def validate_plot(self):
		"""A Plot is undeveloped land: never occupied. Plots sit only in "Undeveloped plot" buildings."""
		building_type = self.building and frappe.db.get_value("Building", self.building, "building_type")
		if (self.unit_type == "Plot") != (building_type == "Undeveloped plot"):
			frappe.throw(_("Unit type Plot goes with building type Undeveloped plot, and only with it."))
		if self.unit_type == "Plot" and any(is_active_row(r) for r in self.occupants):
			frappe.throw(_("A plot cannot be occupied."))
		if building_type == "Compound (mixed)" and not self.unit_type:
			frappe.throw(_("Choose the unit type: this building is a mixed compound."))

	def validate_willcrown_numbering(self):
		"""Willcrown numbers its flats without a 13: refuse "Flat 13" in a Willcrown building."""
		from estate_ops.utils.address import WILLCROWN_BLOCK

		if not self.building or frappe.db.get_value("Building", self.building, "block") != WILLCROWN_BLOCK:
			return
		label = " ".join((self.unit_label or "").lower().split())
		if label == "flat 13" or (self.name or self.unit_name or "").upper().endswith("-FLAT-13"):
			frappe.throw(_("Willcrown has no Flat 13: the numbering skips it."))

	def stamp_charge_settings(self):
		"""Every change to a charge setting records who made it and when."""
		before = self.get_doc_before_save()
		previous = {r.name: r for r in before.charge_settings} if before else {}
		fields = ("fee", "billed_party", "amount_override", "waive", "active")
		for row in self.charge_settings:
			old = previous.get(row.name)
			if old is None or any((old.get(f) or None) != (row.get(f) or None) for f in fields):
				row.set_by, row.set_on = frappe.session.user, frappe.utils.now_datetime()

	def guard_self_dealing(self):
		from estate_ops.portal.self_dealing import unit_occupants

		unit_occupants(self)

	def apply_owner_defaults(self):
		"""A unit's own owner gets its contact filled in. Nothing is copied from the Building (decision 43)."""
		if self.owner_customer and not self.owner_contact:
			self.owner_contact = frappe.db.get_value(
				"Dynamic Link", {"parenttype": "Contact", "link_doctype": "Customer", "link_name": self.owner_customer}, "parent"
			)

	def sync_primary_resident(self):
		"""Exactly one Primary Resident per occupied unit: `is_primary` follows the
		role (it is not editable), at most one *active* Primary Resident, and the
		Primary Resident always has the right to request access codes."""
		active_primaries = []
		for row in self.occupants:
			row.is_primary = 1 if row.role == "Primary Resident" else 0
			if is_active_row(row):
				if row.is_primary:
					active_primaries.append(row)
					row.can_generate_codes = 1
		if len(active_primaries) > 1:
			frappe.throw(
				_("A unit has exactly one Primary Resident. End the current one's occupancy before adding another."),
			)

	def refuse_role_changes_by_import(self):
		"""Appointing a Deputy and changing the Primary Resident happen only through their own flows."""
		if not frappe.flags.in_import:
			return
		before = self.get_doc_before_save()
		old_by_row = {r.name: r.role for r in before.occupants} if before else {}
		roles_by_contact = {r.contact: r.role for r in before.occupants} if before else {}
		for row in self.occupants:
			old = old_by_row.get(row.name, roles_by_contact.get(row.contact))
			if row.role == "Deputy" and old != "Deputy":
				frappe.throw(_("Data Import cannot set the Deputy role ({0}). The Primary Resident or the estate office appoints a Deputy.").format(row.contact))
			if row.role == "Primary Resident" and old not in (None, "Primary Resident"):
				frappe.throw(_("Data Import cannot make {0} the Primary Resident. Use Change Primary Resident on the Unit.").format(row.contact))

	def validate_deputy(self):
		"""At most one active Deputy, who is a verified household member and always an
		authorised requester (so counts towards the limit). Stamps who changed a role."""
		before = self.get_doc_before_save()
		previous = {r.name: r.role for r in before.occupants} if before else {}
		stamped = {r.name: r.role_changed_on for r in before.occupants} if before else {}
		deputies = []
		for row in self.occupants:
			old = previous.get(row.name)
			if row.role == "Deputy" and is_active_row(row):
				deputies.append(row)
				row.can_generate_codes = 1
				if old != "Deputy" and not row.whatsapp_verified:
					frappe.throw(_("A Deputy must be a verified household member: their WhatsApp number must be confirmed first."))
			changed = old != row.role if old is not None else row.role == "Deputy"
			if changed and row.role_changed_on == stamped.get(row.name):  # not already stamped by deputy.py
				row.role_changed_by, row.role_changed_on = frappe.session.user, frappe.utils.now_datetime()
		if len(deputies) > 1:
			frappe.throw(_("A unit has at most one Deputy."))

	def apply_occupancy_derived_fields(self):
		"""occupant (the billed Customer), status and owner_occupied are worked out
		from the Primary Resident, never typed in."""
		primary = next((r for r in self.occupants if r.is_primary and is_active_row(r)), None)
		self.occupant = primary.customer if primary else None
		self.status = "Occupied" if primary else "Vacant"

		from estate_ops.utils.ownership import effective_of

		customer, contact = effective_of(self)  # the building's owner living in their own flat is an owner-occupier too
		self.owner_occupied = int(
			bool(primary and ((contact and primary.contact == contact) or (customer and primary.customer == customer)))
		)

	def validate_access_code_requester_limit(self):
		limit = get_setting(self.company, "max_code_requesters_per_unit")
		requesters = [row for row in self.occupants if row.can_generate_codes and is_active_row(row)]
		if len(requesters) > limit:
			frappe.throw(
				_(
					"This household already has {0} authorised users. Remove one first"
				).format(limit)
			)

	def validate_special_code_rights(self):
		is_manager = bool({"Estate Manager", "Estate President"} & set(frappe.get_roles())) or frappe.session.user == "Administrator"
		is_manager = is_manager or bool(self.flags.short_let_action)  # the action has its own role check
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
				# Their active Special codes are cancelled in on_update
				# (cancel_codes_for_changed_rows), once the change is saved.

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

		from estate_ops.portal import ownership

		ownership.record_direct_change(self)
		sync_verified_occupants(self)
		self.cancel_codes_for_changed_rows()
		from estate_ops.access.deputy import notify_role_changes

		notify_role_changes(self, self.get_doc_before_save())

	def cancel_codes_for_changed_rows(self):
		"""Removing a requester, moving them out, or revoking their special-code
		right takes effect immediately: their unused codes are cancelled
		(spec section 4). One place, so the desk, the WhatsApp REMOVE command
		and the Move-out action all behave the same."""
		from estate_ops.access.service import cancel_codes

		before = self.get_doc_before_save()
		if not before:
			return
		current = {row.name: row for row in self.occupants}
		today_ = frappe.utils.today()
		for old in before.occupants:
			if not old.contact:
				continue
			row = current.get(old.name)
			gone = row is None
			ended = bool(row and row.active_to and str(row.active_to) <= today_ and not (old.active_to and str(old.active_to) <= today_))
			lost_codes = bool(row and old.can_generate_codes and not row.can_generate_codes)
			if gone or ended or lost_codes:
				cancel_codes(old.contact, "Requester removed or moved out", unit=self.name)
			elif row and old.can_generate_special_codes and not row.can_generate_special_codes:
				cancel_codes(old.contact, "Special-code right revoked", special_only=True, unit=self.name)
