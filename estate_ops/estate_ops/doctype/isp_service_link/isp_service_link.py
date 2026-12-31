import frappe
from frappe.model.document import Document


class ISPServiceLink(Document):
	def on_trash(self):
		frappe.throw("ISP Service Link is a record and cannot be deleted.")
