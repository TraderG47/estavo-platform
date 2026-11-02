import frappe
from frappe import _
from frappe.model.document import Document

DEFAULT_ACCESS_CODE_REQUESTER_LIMIT = 3


class Unit(Document):
	def validate(self):
		self.validate_access_code_requester_limit()

	def validate_access_code_requester_limit(self):
		limit = (
			frappe.db.get_value(
				"Company", self.company, "access_code_requester_limit"
			)
			or DEFAULT_ACCESS_CODE_REQUESTER_LIMIT
		)
		requesters = [row for row in self.occupants if row.can_generate_codes]
		if len(requesters) > limit:
			frappe.throw(
				_(
					"This household already has {0} authorised users, remove one first"
				).format(limit)
			)
