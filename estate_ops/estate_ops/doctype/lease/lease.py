import frappe  # noqa: F401
from frappe.model.document import Document


class Lease(Document):
	def validate(self):
		from estate_ops.rentals import leases

		leases.validate(self)

	def on_trash(self):
		frappe.throw("A lease is a record and is never deleted: end it instead.")
