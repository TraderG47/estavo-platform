import frappe
from frappe.model.document import Document


class ApprovalRequest(Document):
	"""Kept for good: decided only through estate_ops.approvals (approve / reject), never deleted."""

	def on_trash(self):
		frappe.throw("An approval request cannot be deleted.")
