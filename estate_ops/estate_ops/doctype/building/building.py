import frappe
from frappe.model.document import Document


class Building(Document):
	def validate(self):
		self.ensure_owner_contact()

	def ensure_owner_contact(self):
		"""Bulk-import convenience: owner name + WhatsApp number on the Building row
		create (or reuse) the landlord's Contact and set Owner (Contact). The
		landlord is for administration, escalation and owner-billed charges only: they
		are not a household member and get no access-code rights."""
		if self.owner_contact or not self.owner_whatsapp or not self.owner_first_name:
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
