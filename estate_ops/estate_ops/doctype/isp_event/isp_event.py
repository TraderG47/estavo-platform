import frappe
from frappe.model.document import Document


class ISPEvent(Document):
	def on_trash(self):
		frappe.throw("ISP Event is a record and cannot be deleted.")
