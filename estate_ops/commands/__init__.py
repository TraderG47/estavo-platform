"""bench commands for payments.

  bench --site <site> load-gateway-secret "<account>" --file ~/gitops/secrets/squad-<name>.env
  bench --site <site> squad-test-webhook <reference> [--status SUCCESS] [--amount N]   (mock accounts only)

Neither ever prints a secret key."""

import json
import os
import stat

import click
import frappe
from frappe.commands import get_site, pass_context


def read_env_value(path: str, var: str) -> str:
	"""One VAR=value from an env file (a file only its owner may read). Never echoed."""
	mode = os.stat(path).st_mode
	if mode & (stat.S_IRWXG | stat.S_IRWXO):
		raise click.ClickException(f"{path} is readable by other users. Run: chmod 600 {path}")
	with open(path) as f:
		for line in f:
			line = line.strip()
			if line and not line.startswith("#") and "=" in line:
				name, _, value = line.partition("=")
				if name.strip() == var:
					return value.strip().strip("'\"")
	raise click.ClickException(f"{var} is not set in {path}")


def load_secret_into(account: str, path: str, var: str = "SQUAD_SECRET_KEY") -> str:
	"""Load the key from the file into the account (validated against its environment). Returns a message without the key."""
	key = read_env_value(path, var)
	frappe.set_user("Administrator")
	doc = frappe.get_doc("Payment Gateway Account", account)
	doc.secret_key = key
	doc.save(ignore_permissions=True)
	frappe.db.commit()
	return f"Secret key loaded into {account!r} ({doc.environment}). {doc.key_status}. The key was not shown."


def fire_test_webhook(reference: str, status: str = "SUCCESS", amount: float | None = None) -> tuple:
	"""A correctly signed webhook for one of our references, through the real handler. Mock accounts only."""
	from estate_ops.payments import processing
	from estate_ops.payments.squad import signature_for

	txn = frappe.db.get_value("Gateway Transaction", {"our_ref": reference}, ["gateway_account", "gross_amount"], as_dict=True)
	if not txn:
		raise click.ClickException(f"No session with reference {reference}.")
	account = frappe.get_doc("Payment Gateway Account", txn.gateway_account)
	if not account.mock_mode:
		raise click.ClickException(f"{account.name} is not in mock mode; refusing to forge a webhook for a real account.")
	secret = account.get_password("secret_key", raise_exception=False)
	if not secret:
		raise click.ClickException("The account has no secret key to sign with.")
	payload = {
		"transaction_reference": f"MOCKSQD{frappe.generate_hash(length=10).upper()}", "merchant_reference": reference,
		"amount_received": f"{(amount if amount is not None else txn.gross_amount):.2f}", "transaction_status": status, "sender_name": "MOCK SENDER",
	}
	result = processing.handle_webhook(account.name, json.dumps(payload).encode(), signature_for(payload, secret))
	frappe.db.commit()
	return result


@click.command("load-gateway-secret")
@click.argument("account")
@click.option("--file", "path", required=True, type=click.Path(exists=True, dir_okay=False), help="An env file holding the key")
@click.option("--var", default="SQUAD_SECRET_KEY", show_default=True)
@pass_context
def load_gateway_secret(context, account, path, var):
	"""Load a gateway account's secret key from a file. The key is checked against the account's
	environment (sandbox_sk_ only on sandbox) and is never printed or logged."""
	frappe.init(site=get_site(context))
	frappe.connect()
	try:
		click.echo(load_secret_into(account, path, var))
	finally:
		frappe.destroy()


@click.command("squad-test-webhook")
@click.argument("reference")
@click.option("--status", default="SUCCESS", show_default=True, type=click.Choice(["SUCCESS", "MISMATCH", "EXPIRED"]))
@click.option("--amount", type=float, default=None, help="Naira received (default: exactly what the session expects)")
@pass_context
def squad_test_webhook(context, reference, status, amount):
	"""Fire a correctly signed Squad webhook for one of our references, through the same code the
	real endpoint uses. Only for MOCK-mode accounts: it signs with the account's own key."""
	frappe.init(site=get_site(context))
	frappe.connect()
	try:
		code, detail = fire_test_webhook(reference, status, amount)
		click.echo(f"HTTP {code}: {detail}")
	finally:
		frappe.destroy()


commands = [load_gateway_secret, squad_test_webhook]
