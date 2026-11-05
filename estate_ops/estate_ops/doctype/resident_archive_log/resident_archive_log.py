import frappe
from frappe import _
from frappe.model.document import Document


class ResidentArchiveLog(Document):
	"""Audit trail of Former Resident archive/purge actions. It holds no personal
	data (only the anonymised ID, who, when, what was covered and where the encrypted
	export lives) and can't be edited or deleted."""

	def on_trash(self):
		frappe.throw(_("The archive log is an audit trail and can't be deleted."))

	def before_save(self):
		if not self.is_new():
			frappe.throw(_("The archive log can't be edited."))
