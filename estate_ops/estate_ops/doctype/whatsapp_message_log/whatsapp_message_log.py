import frappe
from frappe.model.document import Document
from frappe.utils import add_to_date, now_datetime


class WhatsAppMessageLog(Document):
	@staticmethod
	def clear_old_logs(days=90):
		frappe.db.delete("WhatsApp Message Log", {"creation": ["<", add_to_date(now_datetime(), days=-days)]})
