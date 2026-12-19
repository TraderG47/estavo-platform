import re

import frappe
from frappe.model.document import Document

from estate_ops.payments import accounting, fees, gateway
from estate_ops.payments.providers import GatewayError, get_adapter

class EstatePaymentGateway(Document):
	def validate(self):
		if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", self.gateway_id or ""):
			frappe.throw("The ID may only hold lowercase letters, digits and hyphens (it is the record's name), e.g. paystack-test.")
		self.account_name = (self.account_name or self.gateway_id).strip()
		self.provider = "Paystack"
		if self.environment == "live" and (self.is_new() or self.has_value_changed("environment")):
			self.refuse_live_unless_master()
		if not self.is_new() and self.has_value_changed("environment"):
			self.refuse_if_in_use_in_another_mode()
		self.check_fee_schedule()
		for row in self.companies:
			row.clearing_account = accounting.ensure_for(row.company, self.name, self.environment, self.account_name, self.provider)["clearing"]

	def check_fee_schedule(self):
		"""The fee the payer adds on top lives on the account; blanks take Paystack's published schedule. A 0 is a value
		(no flat fee, no waiver, no cap), never a blank."""
		self.own_fee_schedule = 1
		if self.is_new():
			for field, value in fees.PAYSTACK_DEFAULTS.items():
				if self.get(field) in (None, ""):
					self.set(field, value)
		if not 0 <= float(self.fee_percent or 0) < 100:
			frappe.throw("The fee percentage must be from 0 up to (not including) 100.")
		if min(float(self.fee_flat or 0), float(self.fee_flat_waived_below or 0), float(self.fee_cap or 0)) < 0:
			frappe.throw("The flat fee, its waiver threshold and the fee cap cannot be negative.")
		if not 0 <= float(self.fee_vat_percent if self.fee_vat_percent not in (None, "") else 7.5) <= 100:
			frappe.throw("VAT on the fee must be between 0 and 100 percent.")

	def refuse_live_unless_master(self):
		"""Spec 6, phase 3b: only ESTAVO Master puts a gateway account on live (Administrator works only from bench)."""
		if frappe.session.user != "Administrator" and "ESTAVO Master" not in frappe.get_roles():
			frappe.throw("Only ESTAVO Master can put a gateway account on live.", frappe.PermissionError)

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
			return
		for field, label in (
			("environment", "Environment"), ("mock_mode", "Mock mode"), ("enabled", "Enabled"),
			("own_fee_schedule", "Own fee schedule"), ("fee_percent", "Fee %"), ("fee_flat", "Flat fee"), ("fee_flat_waived_below", "Flat fee waived below"), ("fee_cap", "Fee cap"), ("fee_vat_enabled", "VAT on the fee"), ("fee_vat_percent", "VAT %"),
		):
			if before.get(field) != self.get(field):
				gateway.log_change(f"{label} changed", before.get(field), self.get(field), self.name)

	def on_trash(self):
		if frappe.db.exists("Gateway Transaction", {"gateway_account": self.name}):
			frappe.throw("This account has payment history and cannot be deleted. Disable it instead.")

	@frappe.whitelist()
	def test_connection(self):
		"""Ask estavo-hooks how this estate stands: key mode, licence, subaccount."""
		if not {"System Manager", "Estate Administrator"} & set(frappe.get_roles()):
			frappe.throw("Only an Estate Administrator can test the gateway connection.", frappe.PermissionError)
		try:
			return {"ok": True, "message": get_adapter(self).test_connection()}
		except GatewayError as e:
			return {"ok": False, "message": str(e)}

	@frappe.whitelist()
	def test_paystack(self, send_webhook: int = 0):
		"""The "Test Paystack" button (spec 6, phase 3b): estavo-hooks checks the key, its environment against this estate's
		and this account's, gives the webhook URL and, when asked, sends itself a signed self-test through Cloudflare and NPM.
		ESTAVO Master and System Manager only; every press, with its result, goes in the Master Action Log."""
		return run_paystack_test(self, int(send_webhook or 0))


TEST_ROLES = {"ESTAVO Master", "System Manager"}


def run_paystack_test(account, send_webhook: int = 0) -> dict:
	import json

	from estate_ops import master
	from estate_ops.payments import hooks_client

	if not TEST_ROLES & set(frappe.get_roles()):
		frappe.throw("Only ESTAVO Master or a System Manager can test Paystack.", frappe.PermissionError)
	try:
		out = hooks_client.call("POST", "/v1/selftest", {"account_environment": account.environment, "send_webhook": bool(send_webhook)})
	except hooks_client.HooksError as e:
		out = {"ok": False, "checks": [{"name": "estavo-hooks", "ok": False, "detail": str(e)}]}
	summary = "; ".join(f"{c.get('name')}: {'pass' if c.get('ok') else 'FAIL'}" for c in out.get("checks") or [])
	master.log_action("Test Paystack" + (" (with test webhook)" if send_webhook else ""), target=account.name,
	                  reason="ok" if out.get("ok") else "failed",
	                  details=json.dumps({"by": frappe.session.user, "summary": summary, "checks": out.get("checks")}, default=str))
	return out
