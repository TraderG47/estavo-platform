import frappe
from frappe.model.document import Document
from frappe.utils import add_to_date, now_datetime


class WhatsAppStatusEvent(Document):
	"""One status webhook from Meta (sent, delivered, read, failed), stored raw. An event that matches no message of ours is kept too
	(matched = 0). Raw events are kept for the days set in Log Settings."""

	@staticmethod
	def clear_old_logs(days=60):
		frappe.db.delete("WhatsApp Status Event", {"creation": ["<", add_to_date(now_datetime(), days=-days)]})
