"""Schema guarantees that a DocType JSON cannot express."""

import frappe


def after_migrate():
	"""(gateway account, Squad reference) is unique on a Gateway Transaction. NULLs stay distinct,
	so sessions that have not received a payment yet do not clash."""
	if not frappe.db.table_exists("Gateway Transaction"):
		return
	from estate_ops.payments import service_user

	service_user.ensure()  # the "Payment Gateway" user, its roles and its Company permission (safe to re-run)
	frappe.db.add_unique("Gateway Transaction", ["gateway_account", "squad_transaction_ref"], constraint_name="unique_gateway_squad_ref")
	# straight after a deploy, ask Squad about every open session (a missed webhook during the restart); in the background
	if frappe.flags.in_test:
		return
	frappe.enqueue("estate_ops.payments.jobs.reconcile_after_deploy", queue="long", enqueue_after_commit=True)
