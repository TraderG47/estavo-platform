import re

import frappe
from frappe import _
from frappe.model.document import Document

from estate_ops.utils.address import WILLCROWN_BLOCK


class Building(Document):
	def _set_defaults(self):
		self.default_occupant_services_only()  # before Frappe fills the unticked box in as 0
		super()._set_defaults()

	def before_insert(self):
		self.default_occupant_services_only()  # Data Import skips _set_defaults

	def default_occupant_services_only(self):
		"""Ticked on a new Willcrown building (decision 45), unless it was explicitly left unticked."""
		if self.is_new() and self.get("occupant_services_only") is None and self.block == WILLCROWN_BLOCK:
			self.occupant_services_only = 1

	def validate(self):
		from estate_ops.utils import ownership

		self.validate_naming()
		ownership.check_building(self)
		self.ensure_owner_contact()

	def on_update(self):
		"""A change of the building's owner is a change for each unit it covers: history and owner-occupier."""
		before = self.get_doc_before_save()
		if not before or (before.owner_customer or None, before.owner_contact or None) == (self.owner_customer or None, self.owner_contact or None):
			return
		from estate_ops.utils import ownership

		if (before.owner_customer or None) != (self.owner_customer or None):
			ownership.log_change("Building", self.name, self.company, before.owner_customer, self.owner_customer)
		for name in frappe.get_all("Unit", filters={"building": self.name}, pluck="name"):
			unit = frappe.get_doc("Unit", name)
			if unit.owner_customer or unit.owner_contact:
				continue
			unit.flags.ownership_change = {"former": before.owner_customer, "source": "Direct edit"}
			unit.save(ignore_permissions=True)

	def validate_naming(self):
		"""New buildings: KBH + the house number as written (KBH5c, KBH9-11), or WCB + the block number; no zero-padding."""
		name = self.building_name or ""
		if not self.is_new() or not name.upper().startswith(("KBH", "WCB")):
			return
		pattern = r"KBH[1-9]\d*[a-z]?(-[1-9]\d*[a-z]?)?" if name.upper().startswith("KBH") else r"WCB[1-9]\d*"
		if not re.fullmatch(pattern, name):
			frappe.throw(_("Name this building like KBH5c, KBH9-11 or WCB3: no leading zeros."))

	def ensure_owner_contact(self):
		"""Bulk-import convenience: owner name + WhatsApp number on the Building row
		create (or reuse) the landlord's Contact and set Owner (Contact). The
		landlord is for administration, escalation and owner-billed charges only: they
		are not a household member and get no access-code rights."""
		if self.owner_contact:
			return
		if not self.owner_whatsapp or not self.owner_first_name:
			if self.owner_customer:  # no bulk columns: the Customer's own contact
				self.owner_contact = frappe.db.get_value(
					"Dynamic Link", {"parenttype": "Contact", "link_doctype": "Customer", "link_name": self.owner_customer}, "parent"
				)
			return
		from estate_ops.whatsapp.contacts import normalize_phone

		target = normalize_phone(self.owner_whatsapp)
		for name in frappe.get_all("Contact", filters=[["mobile_no", "like", f"%{target}"]], pluck="name"):
			if normalize_phone(frappe.db.get_value("Contact", name, "mobile_no") or "") == target:
				self.owner_contact = name
				return
		contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": self.owner_first_name,
				"last_name": self.owner_last_name,
				"phone_nos": [{"phone": self.owner_whatsapp, "is_primary_phone": 1, "is_primary_mobile_no": 1}],
			}
		)
		if self.owner_customer:
			contact.append("links", {"link_doctype": "Customer", "link_name": self.owner_customer})
		contact.insert(ignore_permissions=True)
		self.owner_contact = contact.name
