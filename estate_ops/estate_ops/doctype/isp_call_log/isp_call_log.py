import frappe
from frappe.model.document import Document


class ISPCallLog(Document):
	def on_trash(self):
		frappe.throw("ISP Call Log is a record and cannot be deleted.")
