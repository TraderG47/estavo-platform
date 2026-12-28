import frappe  # noqa: F401
from frappe.model.document import Document


class LeaseDocument(Document):
	def validate(self):
		from estate_ops.rentals import leases

		leases.document_validate(self)

	def after_insert(self):
		from estate_ops.rentals import leases

		leases.mark_superseded(self)

	def on_trash(self):
		frappe.throw("Lease documents are kept: a new upload supersedes an old one, nothing is deleted.")
