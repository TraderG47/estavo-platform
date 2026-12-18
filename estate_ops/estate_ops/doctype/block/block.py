import frappe
from frappe import _
from frappe.model.document import Document


class Block(Document):
	def validate(self):
		"""Whether a block's move-outs need landlord clearance is configuration for the System Manager (addendum §8)."""
		before = self.get_doc_before_save()
		old = int(before.requires_landlord_clearance or 0) if before else 1
		new = 1 if self.requires_landlord_clearance is None else int(self.requires_landlord_clearance)
		if old != new and not ({"Estate Administrator", "System Manager"} & set(frappe.get_roles())):
			frappe.throw(_("Only an Estate Administrator can change whether this block needs landlord clearance."), frappe.PermissionError)
