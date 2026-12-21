"""bench commands for payments.

  bench --site <site> paystack-test-webhook <reference> [--event charge.success] [--amount N]   (mock accounts only)

The site holds no Paystack key (estavo-hooks does, spec 4.1), so there is no command to load one. The test command
forwards a mock event exactly as estavo-hooks does: signed with this site's estavo-hooks credential."""

import json

import click
import frappe
from frappe.commands import get_site, pass_context


def mock_event(reference: str, event: str = "charge.success", amount: float | None = None, verify_status: str | None = None) -> bytes:
	"""A Paystack event for one of our references, with the verify answer Paystack would give set up to match (MOCK mode only)."""
	from decimal import Decimal

	from estate_ops.payments import paystack

	txn = frappe.db.get_value("Gateway Transaction", {"our_ref": reference}, ["gateway_account", "gross_amount"], as_dict=True)
	if not txn:
		raise click.ClickException(f"No session with reference {reference}.")
	account = frappe.get_doc("Estate Payment Gateway", txn.gateway_account)
	if not account.mock_mode:
		raise click.ClickException(f"{account.name} is not in mock mode; refusing to forge an event for a real account.")
	kobo = int((Decimal(str(amount if amount is not None else txn.gross_amount)) * 100).to_integral_value())
	data = {"id": int(frappe.generate_hash(length=8), 16) % 10**9, "reference": reference, "amount": kobo, "currency": "NGN", "channel": "card",
		"status": "success" if event == "charge.success" else "failed", "gateway_response": "Declined" if event != "charge.success" else "Successful",
		"authorization": {"sender_name": "MOCK PAYER", "sender_bank": "Mock Bank"}}
	if verify_status:
		data["status"] = verify_status
	if not event.startswith("refund."):
		paystack.MOCK_VERIFY[reference] = dict(data)
	return json.dumps({"event": event, "data": data}).encode()


def fire_test_event(reference: str, event: str = "charge.success", amount: float | None = None, verify_status: str | None = None) -> tuple:
	from estate_ops.payments import hooks_client

	raw = mock_event(reference, event, amount, verify_status)
	token = frappe.conf.get("estavo_hooks_token")
	if not token:
		raise click.ClickException("This site has no estavo-hooks credential (ops/tenant.py hooks-credential).")
	import hashlib
	import hmac
	import time

	ts = str(int(time.time()))
	account_env = frappe.db.get_value("Estate Payment Gateway", frappe.db.get_value("Gateway Transaction", {"our_ref": reference}, "gateway_account"), "environment")
	env = "live" if account_env == "live" else "test"
	sig = hmac.new(token.encode(), f"{ts}.{env}.".encode() + raw, hashlib.sha256).hexdigest()
	result = hooks_client.handle_event(raw, ts, sig, env=env)
	frappe.db.commit()
	return result


@click.command("paystack-test-webhook")
@click.argument("reference")
@click.option("--event", default="charge.success", show_default=True, type=click.Choice(["charge.success", "charge.failed", "refund.processed"]))
@click.option("--amount", type=float, default=None, help="Naira (default: exactly what the session expects)")
@pass_context
def paystack_test_webhook(context, reference, event, amount):
	"""Forward a mock Paystack event for one of our references through the real handler. MOCK-mode accounts only."""
	frappe.init(site=get_site(context))
	frappe.connect()
	try:
		code, detail = fire_test_event(reference, event, amount)
		click.echo(f"HTTP {code}: {detail}")
	finally:
		frappe.destroy()


commands = [paystack_test_webhook]
