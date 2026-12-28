import frappe
from frappe.model.document import Document


class RenterIDView(Document):
	def on_trash(self):
		if not frappe.flags.renter_application_purge:
			frappe.throw("This record is removed only by the retention job.")
