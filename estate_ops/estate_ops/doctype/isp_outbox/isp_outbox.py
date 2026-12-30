import frappe
from frappe.model.document import Document


class ISPOutbox(Document):
	def on_trash(self):
		frappe.throw("ISP Outbox is a record and cannot be deleted.")
