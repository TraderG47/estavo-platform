"""Rent module R1b: where the rent collected for a building is paid (spec 17). One Paystack subaccount per building per environment, made through
estavo-hooks (the only holder of the Paystack key): the staff member picks the bank, the bank says who holds the account, and the person types that name
back to confirm it is the owner's account. A change needs a reason, is logged here and in the platform ledger, makes a NEW subaccount, and so applies only
to payments started afterwards; a payment already started keeps the subaccount it began with (it is recorded on the payment at initialisation, R3).

No bank detail is stored on the site beyond the account NAME and the last four digits; the full number lives only in estavo-hooks' ledger."""
import urllib.parse

import frappe

from estate_ops import roles
from estate_ops.payments import hooks_client
from estate_ops.rentals import owners

PAYEE_ROLES = (roles.PRESIDENT, roles.ADMIN, roles.FINANCE)


def _allowed():
	roles.require(PAYEE_ROLES, "Only the Estate President, Administrator or Finance Office may set a building's payee.")


def _building(name: str):
	if not frappe.db.exists("Building", name):
		frappe.throw("No such building.", frappe.DoesNotExistError)
	doc = frappe.get_doc("Building", name)
	if not owners.enabled(doc.company):
		frappe.throw("Rentals are not switched on for this estate.")
	return doc


def _hooks(method: str, path: str, body: dict | None = None) -> dict:
	try:
		return hooks_client.call(method, path, body)
	except hooks_client.HooksError as e:
		frappe.throw(str(e))


def label(payee: dict | None) -> str:
	return f"{payee['account_name']} ({payee['account']})" if payee else ""


@frappe.whitelist(methods=["GET"])
def banks():
	_allowed()
	return _hooks("GET", "/v1/banks")["banks"]


@frappe.whitelist(methods=["POST"])
def lookup(building: str, bank_code: str, account_number: str):
	"""Who holds the account, according to the bank. Nothing is made or saved."""
	_allowed()
	_building(building)
	return _hooks("POST", "/v1/payee/lookup", {"bank_code": bank_code, "account_number": account_number})


@frappe.whitelist(methods=["GET"])
def current(building: str):
	_allowed()
	_building(building)
	return _hooks("GET", "/v1/payee/" + urllib.parse.quote(building, safe=""))


@frappe.whitelist(methods=["POST"])
def save(building: str, bank_code: str, account_number: str, confirmed_name: str, reason: str = ""):
	_allowed()
	doc = _building(building)
	before = _hooks("GET", "/v1/payee/" + urllib.parse.quote(building, safe="")).get("payee")
	if before and len((reason or "").strip()) < 3:
		frappe.throw("A change of payee needs a reason.")
	out = _hooks("POST", "/v1/payee", {"building": building, "business_name": f"{doc.company} - {doc.building_name}"[:100], "bank_code": bank_code,
	                                    "account_number": account_number, "confirmed_name": confirmed_name, "reason": (reason or "").strip(),
	                                    "by": frappe.session.user})
	payee = out["payee"]
	frappe.db.set_value("Building", building, {"payee_account_name": payee["account_name"], "payee_account": payee["account"], "payee_status": payee["status"],
	                                           "payee_environment": out.get("environment") or "", "payee_bank_code": payee["bank_code"]}, update_modified=False)
	frappe.get_doc({"doctype": "Building Payee Change", "building": building, "changed_on": frappe.utils.now_datetime(), "changed_by": frappe.session.user,
	                "environment": out.get("environment") or "", "previous": label(before), "new": label(payee),
	                "reason": (reason or "").strip() or "first payee"}).insert(ignore_permissions=True)
	return {"payee": payee, "changed": bool(before)}
