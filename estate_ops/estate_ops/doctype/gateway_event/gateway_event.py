import frappe
from frappe.model.document import Document
from frappe.utils import add_to_date, now_datetime


class GatewayEvent(Document):
	@staticmethod
	def clear_old_logs(days=365):
		frappe.db.delete("Gateway Event", {"creation": ["<", add_to_date(now_datetime(), days=-days)]})
		# rejected (bad signature) events are noise after a quarter
		frappe.db.delete("Gateway Event", {"event_status": "REJECTED_SIGNATURE", "creation": ["<", add_to_date(now_datetime(), days=-min(days, 90))]})
