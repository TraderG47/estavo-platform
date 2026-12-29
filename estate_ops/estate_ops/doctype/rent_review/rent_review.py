import frappe
from frappe.model.document import Document


class RentReview(Document):
	def on_trash(self):
		frappe.throw("A rent review is a record and cannot be deleted: a review that will not go ahead is withdrawn.")
