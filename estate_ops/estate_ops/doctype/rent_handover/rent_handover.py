import frappe
from frappe.model.document import Document


class RentHandover(Document):
	def validate(self):
		from estate_ops.rentals import held

		if not self.is_new():
			frappe.throw("A handover is a record and is not edited: reverse it and record a new one.")
		held.check_new(self)

	def after_insert(self):
		from estate_ops.rentals import held

		held.post_journal(self)

	def on_trash(self):
		frappe.throw("A handover is a record and cannot be deleted: reverse it.")
