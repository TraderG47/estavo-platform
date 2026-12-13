import frappe
from frappe.model.document import Document
from frappe.utils import add_to_date, now_datetime


class EstateNotificationLog(Document):
	@staticmethod
	def clear_old_logs(days=365):
		frappe.db.delete("Estate Notification Log", {"creation": ["<", add_to_date(now_datetime(), days=-days)]})
