import frappe

from estate_ops import branding
from frappe.model.document import Document
from frappe.utils import now_datetime

from estate_ops.access import guard_keys
from estate_ops.whatsapp.contacts import normalize_phone
from estate_ops.whatsapp.notify import wa_id


class GateGuard(Document):
	def validate(self):
		self.full_name = " ".join((self.full_name or "").split())
		before = self.get_doc_before_save()
		if self.status != guard_keys.FORMER:
			self.validate_number(before)
		self.validate_session_length(before)
		if self.default_gate and frappe.db.get_value("Gate", self.default_gate, "company") != self.company:
			frappe.throw("The default gate must be a gate of this estate.")

	def validate_number(self, before):
		number = wa_id(self.whatsapp_number)
		if len(number) < 10:
			frappe.throw("A WhatsApp number is required.")
		self.whatsapp_number = "+" + number
		self.phone_key = normalize_phone(number)
		if guard_keys.guard_with_number(number, exclude=self.name):
			frappe.throw("Another guard already has this number.")
		changed = not before or before.phone_key != self.phone_key
		if changed and guard_keys.number_is_resident(number):
			frappe.throw(guard_keys.RESIDENT_NUMBER)
		if before and changed:
			# a key already on its way to the old number must not work
			for name in frappe.get_all("Gate Key", filters={"guard": self.name, "status": "Unused"}, pluck="name"):
				frappe.db.set_value("Gate Key", name, {"status": "Cancelled", "cancelled_by": frappe.session.user,
					"cancelled_on": now_datetime(), "cancel_reason": "The guard's number changed"})

	def validate_session_length(self, before):
		hours = guard_keys.SESSION_HOURS.get(self.session_length)
		if not hours or hours > guard_keys.MAX_SESSION_HOURS:
			frappe.throw("A session can be at most 7 days (168 hours).")
		self.session_hours = hours
		if before and before.session_length != self.session_length:
			guard_keys.log_action(self.name, "Session length change", details=f"{before.session_length} to {self.session_length}", company=self.company)

	def before_insert(self):
		self.status = "Active"
		self.registered_on = now_datetime()

	def after_insert(self):
		self.db_set("user", self.ensure_user(), update_modified=False)

	def ensure_user(self) -> str:
		"""The guard's login: the Security-Gate-only account picked, or a new one with no usable password."""
		if self.user:
			if not guard_keys.guard_only(self.user):
				frappe.throw("Only an account whose one role is Security Gate can be linked to a guard.")
			if frappe.db.exists("Gate Guard", {"user": self.user, "name": ["!=", self.name], "status": ["!=", guard_keys.FORMER]}):
				frappe.throw("That account already belongs to another guard.")
			company = frappe.db.get_value("User", self.user, "estate_company")
			if company and company != self.company:
				frappe.throw("That account belongs to another estate.")
			frappe.db.set_value("User", self.user, "estate_company", self.company)
			return self.user

		domain = frappe.db.get_value("Estate Settings", self.company, "resident_email_domain") or branding.SERVICE_DOMAIN
		email = f"{self.name}@guards.{domain}".lower()
		first, _, last = self.full_name.partition(" ")
		user = frappe.get_doc({
			"doctype": "User", "email": email, "first_name": first, "last_name": last, "user_type": "Website User",
			"send_welcome_email": 0, "is_placeholder_email": 1, "estate_company": self.company,
			"roles": [{"role": "Security Gate"}],
		})
		user.flags.no_welcome_mail = True
		user.insert(ignore_permissions=True)
		return user.name
