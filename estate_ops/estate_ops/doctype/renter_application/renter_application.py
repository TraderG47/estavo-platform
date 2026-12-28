import frappe
from frappe.model.document import Document


class RenterApplication(Document):
	def validate(self):
		from estate_ops.rentals import applications

		applications.validate(self)

	def on_trash(self):
		if not frappe.flags.renter_application_purge:
			frappe.throw("A renter application is removed only by the retention job.")
