import frappe
from frappe.model.document import Document


class RenewalOffer(Document):
	def on_trash(self):
		frappe.throw("A renewal offer is a record and cannot be deleted: an offer that will not go ahead is withdrawn.")
