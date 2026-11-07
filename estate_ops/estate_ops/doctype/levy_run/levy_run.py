import frappe
from frappe.model.document import Document


class LevyRun(Document):
	def validate(self):
		if flt_amount(self.amount) <= 0:
			frappe.throw("The levy amount must be more than zero.")
		if self.target == "Block" and not self.block:
			frappe.throw("Choose the block.")
		if self.target == "Unit type" and not self.unit_type:
			frappe.throw("Choose the unit type.")


def flt_amount(value):
	return frappe.utils.flt(value)
