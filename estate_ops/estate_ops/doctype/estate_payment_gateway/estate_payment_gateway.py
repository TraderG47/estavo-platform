import re

import frappe
from frappe.model.document import Document

from estate_ops.payments import accounting, gateway
from estate_ops.payments.providers import GatewayError, get_adapter

PREFIX = {"sandbox": "sandbox_sk_", "live": "sk_"}


def key_matches_environment(key: str, environment: str) -> bool:
	"""A sandbox key (sandbox_sk_...) only on a sandbox account, a live key (sk_...) only on a live one."""
	if environment == "sandbox":
		return key.startswith("sandbox_sk_")
	return key.startswith("sk_") and not key.startswith("sandbox_")


class EstatePaymentGateway(Document):
	def validate(self):
		if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", self.gateway_id or ""):
			frappe.throw("The ID may only hold lowercase letters, digits and hyphens (it is the record's name), e.g. squad-sandbox.")
		self.account_name = (self.account_name or self.gateway_id).strip()
		self.check_key_and_environment()
		self.webhook_url = webhook_url()
		for row in self.companies:
			row.clearing_account = accounting.ensure_for(row.company, self.name, self.environment, self.account_name)["clearing"]

	def check_key_and_environment(self):
		given = (self.get("secret_key") or "").strip()
		new_key = bool(given) and set(given) != {"*"}
		key = given if new_key else (self.get_password("secret_key", raise_exception=False) if not self.is_new() else "")
		if key and not key_matches_environment(key, self.environment):
			frappe.throw(
				f"This key doesn't belong on a {self.environment} account: a sandbox account needs a sandbox_sk_ key, a live account an sk_ key."
			)
		if new_key:
			self.secret_key = given
			self.flags.key_changed = True
			self.key_changed_on, self.key_changed_by = frappe.utils.now_datetime(), frappe.session.user
		if key:
			self.key_status = f"Set, last changed {frappe.utils.formatdate(self.key_changed_on, 'd MMM yyyy') if self.key_changed_on else 'earlier'} by {self.key_changed_by or 'unknown'}"
		else:
			self.key_status = "Not set"
		if not self.is_new() and self.has_value_changed("environment"):
			self.refuse_if_in_use_in_another_mode()

	def refuse_if_in_use_in_another_mode(self):
		wanted = {"Demo": "sandbox", "Live": "live"}
		for row in frappe.get_all("Estate Settings", filters={"active_gateway_account": self.name, "payment_mode": ["in", list(wanted)]}, fields=["company", "payment_mode"]):
			if wanted[row.payment_mode] != self.environment:
				frappe.throw(f"{row.company} runs {row.payment_mode} mode on this account, which needs a {wanted[row.payment_mode]} account. Switch its payment mode first.")

	def on_update(self):
		if self.flags.skip_change_log:
			return
		before = self.get_doc_before_save()
		if before is None:
			gateway.log_change("Gateway account created", None, f"{self.environment}, mock {'on' if self.mock_mode else 'off'}", self.name)
			if self.flags.key_changed:
				gateway.log_change("Secret key set", None, "(key not shown)", self.name)
			return
		if self.flags.key_changed:
			gateway.log_change("Secret key changed", None, "(key not shown)", self.name)
		for field, label in (("environment", "Environment"), ("mock_mode", "Mock mode"), ("enabled", "Enabled"), ("target_pool_size", "Target pool size")):
			if before.get(field) != self.get(field):
				gateway.log_change(f"{label} changed", before.get(field), self.get(field), self.name)

	def on_trash(self):
		if frappe.db.exists("Gateway Transaction", {"gateway_account": self.name}):
			frappe.throw("This account has payment history and cannot be deleted. Disable it instead.")

	@frappe.whitelist()
	def top_up_pool(self):
		"""System Manager button: provision pool accounts up to the Target pool size (the same logic as the
		squad-create-pool command). It runs in the background (each call is paced 250 ms apart)."""
		if "System Manager" not in frappe.get_roles():
			frappe.throw("Only a System Manager can top up the pool.", frappe.PermissionError)
		from estate_ops.payments import pool

		needed = pool.needed_to_reach_target(self)
		if needed <= 0:
			return {"started": False, "message": f"Nothing to do: {int(self.pool_accounts_created or 0)} recorded as created, target {int(self.target_pool_size or 0)}. Raise the Target pool size first to add more."}
		frappe.enqueue("estate_ops.payments.pool.provision", queue="long", timeout=1800, gateway_name=self.name, count=None)
		return {"started": True, "message": f"Topping up: {needed} account(s) are being provisioned in the background. Reload this page in a minute to see the count and time."}

	@frappe.whitelist()
	def test_connection(self):
		"""One harmless Squad call with the saved key and environment."""
		if "System Manager" not in frappe.get_roles():
			frappe.throw("Only a System Manager can test a gateway connection.", frappe.PermissionError)
		try:
			return {"ok": True, "message": get_adapter(self).test_connection()}
		except GatewayError as e:
			return {"ok": False, "message": str(e)}


def webhook_url(name: str | None = None) -> str:
	"""The one permanent webhook URL: the same for the sandbox and the live account, with no account name in it."""
	return f"{frappe.utils.get_url()}/api/method/estate_ops.payments.squad.webhook"
