import frappe
from frappe.model.document import Document


class InfractionType(Document):
	def validate(self):
		if frappe.utils.flt(self.default_amount) < 0:
			frappe.throw("The default fine cannot be negative.")
