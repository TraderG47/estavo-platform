import frappe
from frappe.model.document import Document


class LeaseMoveOut(Document):
	def on_trash(self):
		frappe.throw("A move-out is a record and cannot be deleted.")
