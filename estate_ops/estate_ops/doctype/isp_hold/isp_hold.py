import frappe
from frappe.model.document import Document


class ISPHold(Document):
	def on_trash(self):
		frappe.throw("ISP Hold is a record and cannot be deleted.")
