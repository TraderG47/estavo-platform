"""Levy Run (spec §8): one invoice per matching unit, billed to the Unit's owner by
default. Capital and structural levies are per Unit: an owner of three units is billed
three times, on their one Customer, each invoice showing its unit."""

import functools

import frappe
from frappe.utils import getdate, today

from estate_ops.billing.monthly import make_invoice
from estate_ops.utils import billing
from estate_ops.utils.address import unit_address

ROLES = {"Estate Administrator", "System Manager"}  # a levy change waits for the Estate President (approvals.py)


def _bulk_run(fn):
	"""Everything this produces is a bulk or automated send (spec 9a): held while the master switch is off."""

	@functools.wraps(fn)
	def inner(*args, **kwargs):
		from estate_ops.whatsapp import notify

		with notify.bulk():
			return fn(*args, **kwargs)

	return inner


def target_units(run):
	filters = {"company": run.company}
	if run.target == "Block":
		buildings = frappe.get_all("Building", filters={"block": run.block}, pluck="name")
		filters["building"] = ["in", buildings or [""]]
	elif run.target == "Unit type":
		filters["unit_type"] = run.unit_type
	return frappe.get_all("Unit", filters=filters, pluck="name")


@frappe.whitelist()
@_bulk_run
def run_levy(name: str) -> dict:
	if not ROLES & set(frappe.get_roles()):
		frappe.throw("Only an Estate Administrator can run a levy.", frappe.PermissionError)
	run = frappe.get_doc("Levy Run", name)
	if run.status == "Run":
		frappe.throw("This levy has already been run.")
	from estate_ops import approvals

	approvals.levy_run_check(run)  # a levy is a new charge: it waits for the Estate President
	created, exceptions = 0, []
	for unit_name in target_units(run):
		unit = frappe.get_doc("Unit", unit_name)
		if not unit.occupant and unit.unit_type != "Plot":  # a plot is never occupied and can be levied
			exceptions.append(f"{unit_address(unit_name)}: vacant, not billed")
			continue
		customer = billing.billed_customer(unit_name, run.billed_party)
		if not customer:
			exceptions.append(f"{unit_address(unit_name)}: no {run.billed_party.lower()} to bill")
			continue
		if frappe.db.exists("Sales Invoice", {"levy_run": run.name, "unit": unit_name, "customer": customer, "docstatus": ["<", 2]}):
			continue
		try:
			invoice = make_invoice(
				run.company, unit, customer, "Levy", [{"item": run.item, "amount": run.amount}], getdate(today()), run.due_date, label=run.levy
			)
			frappe.db.set_value("Sales Invoice", invoice.name, "levy_run", run.name)
			created += 1
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title="Levy Run: unit failed", message=f"{run.name} {unit_name}")
			exceptions.append(f"{unit_address(unit_name)}: error (see Error Log)")
	frappe.db.set_value("Levy Run", run.name, {"status": "Run", "invoices_created": created, "exceptions": "\n".join(exceptions)})
	frappe.db.commit()
	return {"created": created, "exceptions": exceptions}
