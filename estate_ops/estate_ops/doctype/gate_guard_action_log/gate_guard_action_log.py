import frappe
from frappe.model.document import Document


class GateGuardActionLog(Document):
	"""The audit trail of the gate: written once, never edited or deleted by anyone (retention removes old rows)."""

	def validate(self):
		if not self.is_new():
			frappe.throw("The gate action log cannot be edited.")

	def on_trash(self):
		frappe.throw("The gate action log cannot be deleted.")
