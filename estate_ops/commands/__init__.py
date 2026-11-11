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
	doc = frappe.get_doc("Estate Payment Gateway", account)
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
	account = frappe.get_doc("Estate Payment Gateway", txn.gateway_account)
	if not account.mock_mode:
		raise click.ClickException(f"{account.name} is not in mock mode; refusing to forge a webhook for a real account.")
	secret = account.get_password("secret_key", raise_exception=False)
	if not secret:
		raise click.ClickException("The account has no secret key to sign with.")
	payload = {
		"transaction_reference": f"MOCKSQD{frappe.generate_hash(length=10).upper()}", "merchant_reference": reference,
		"amount_received": f"{(amount if amount is not None else txn.gross_amount):.2f}", "transaction_status": status, "sender_name": "MOCK SENDER",
	}
	result = processing.handle_webhook(json.dumps(payload).encode(), signature_for(payload, secret))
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


@click.command("squad-create-pool")
@click.argument("gateway")
@click.argument("count", required=False, type=click.IntRange(min=1))
@pass_context
def squad_create_pool(context, gateway, count):
	"""Provision Squad transfer accounts for a gateway (POST /virtual-account/create-dynamic-virtual-account, body {},
	250 ms apart). With COUNT: exactly that many. Without: enough to reach the gateway's Target pool size.
	Each result is shown and logged (never a key); the running count is recorded on the gateway."""
	from estate_ops.payments import pool

	frappe.init(site=get_site(context))
	frappe.connect()
	try:
		frappe.set_user("Administrator")
		if not frappe.db.exists("Estate Payment Gateway", gateway):
			raise click.ClickException(f"No gateway {gateway!r}.")
		result = pool.provision(gateway, count, say=click.echo)
		if result["requested"] == 0:
			click.echo("Nothing to do: the pool is already at (or above) its target. Give a COUNT, or raise the Target pool size.")
	finally:
		frappe.destroy()


@click.command("squad-pool-status")
@click.argument("gateway")
@pass_context
def squad_pool_status(context, gateway):
	"""Best-effort pool report, as v1: Squad documents no endpoint that lists pool accounts, so when it cannot tell
	this says UNKNOWN plainly and shows our own record instead. Creates nothing."""
	from estate_ops.payments import pool

	frappe.init(site=get_site(context))
	frappe.connect()
	try:
		if not frappe.db.exists("Estate Payment Gateway", gateway):
			raise click.ClickException(f"No gateway {gateway!r}.")
		report = pool.status(gateway)
		click.echo(report["text"])
		click.echo(f"Recorded as created through this system: {report['recorded']}. Target pool size: {report['target']}. Last top-up: {report['last_top_up'] or 'never'}.")
		click.echo("(No accounts created: pool-status is a read-only check.)")
	finally:
		frappe.destroy()


commands = [load_gateway_secret, squad_test_webhook, squad_create_pool, squad_pool_status]
