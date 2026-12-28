"""Rent module R1b: where the rent collected for a building is paid (spec 17). One Paystack subaccount per building per environment, made through
estavo-hooks (the only holder of the Paystack key): the staff member picks the bank, the bank says who holds the account, and the person types that name
back to confirm it is the owner's account. Because this redirects rent, setting or changing it is only a REQUEST: it waits for an Estate President (never
the person who asked; the President's-own-request rule of approvals.py applies) and the subaccount is made only on approval. If the bank's account name
matches none of the building's active owners, a reason (managing agent, ...) is required and the approval carries a clear warning. When it is approved the
building's primary owner is told by e-mail: account name, bank, last four digits, who asked and who approved. A change makes a NEW subaccount, so it applies
only to payments started afterwards; a payment already started keeps the subaccount it began with (recorded on the payment at initialisation, R3).

The site keeps the account NAME and the last four digits. Until the decision the full number waits, encrypted, with the request; it is erased on approval
(it then lives only in estavo-hooks' ledger) and on rejection."""
import json
import re
import urllib.parse

import frappe
from frappe.utils import today

from estate_ops import approvals, roles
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


def _norm(name) -> str:
	return " ".join(re.sub(r"[^\w\s]", " ", str(name or "")).upper().split())


def matches_an_owner(holder: str, owner_names) -> bool:
	"""The bank's account name is an owner's name: the same words, or all the words of the shorter name (two at least) are in the longer."""
	h = set(_norm(holder).split())
	for name in owner_names:
		o = set(_norm(name).split())
		if not h or not o:
			continue
		small, big = (h, o) if len(h) <= len(o) else (o, h)
		if h == o or (len(small) >= 2 and small <= big):
			return True
	return False


def _owner_names(building: str) -> list:
	return [frappe.db.get_value("Customer", o["owner"], "customer_name") or o["owner"] for o in owners.owners_of(building, today())]


def _secret(req_name: str, value: str):
	from frappe.utils.password import set_encrypted_password

	set_encrypted_password(approvals.DOCTYPE, req_name, value, "payee_account_number")


def _erase_number(req_name: str):
	frappe.db.delete("__Auth", {"doctype": approvals.DOCTYPE, "name": req_name, "fieldname": "payee_account_number"})


@frappe.whitelist(methods=["POST"])
def save(building: str, bank_code: str, account_number: str, confirmed_name: str, reason: str = ""):
	"""Ask for a building's rent payee to be set or changed. Nothing is made until an Estate President approves."""
	_allowed()
	doc = _building(building)
	if frappe.db.exists(approvals.DOCTYPE, {"reference_doctype": "Building", "reference_name": building, "kind": approvals.RENT_PAYEE, "status": approvals.PENDING}):
		frappe.throw("A change of payee for this building is already waiting for the Estate President.")
	reason = " ".join((reason or "").split())
	before = _hooks("GET", "/v1/payee/" + urllib.parse.quote(building, safe="")).get("payee")
	found = _hooks("POST", "/v1/payee/lookup", {"bank_code": bank_code, "account_number": account_number})  # the bank's own name for the account
	holder = found["account_name"]
	if _norm(confirmed_name) != _norm(holder):
		frappe.throw(f"The name you confirmed is not the one the bank holds for that account ({holder}).")
	if before and len(reason) < 3:
		frappe.throw("A change of payee needs a reason.")
	owner_ok = matches_an_owner(holder, _owner_names(building))
	warning = ""
	if not owner_ok:
		if len(reason) < 3:
			frappe.throw("The account name matches none of this building's owners. Say why (for example: managing agent) in the reason.")
		warning = (f"WARNING: the account is held by {holder}, which matches none of this building's current owners "
		           f"({', '.join(_owner_names(building)) or 'none'}). The person asking says: {reason}")
	summary = f"Rent for {building} to be paid to {holder} ({found['account']}, bank {bank_code})" + (f"; replaces {label(before)}" if before else "")
	name = approvals._create(approvals.RENT_PAYEE, doc.company, doc, 0, summary, payload={"building": building, "bank_code": bank_code, "confirmed_name": holder,
	                         "account": found["account"], "reason": reason, "owner_match": owner_ok, "before": label(before)}, commit=False)
	frappe.db.set_value(approvals.DOCTYPE, name, "warning", warning, update_modified=False)
	_secret(name, account_number)
	return {"pending": name, "warning": warning, "message": "Sent to the Estate President for approval. The payee changes only when it is approved."}


def _bank_name(code: str) -> str:
	try:
		return next((b["name"] for b in _hooks("GET", "/v1/banks")["banks"] if b["code"] == code), code)
	except Exception:
		return code


def apply_approved(req):
	"""Called by approvals.approve: make the subaccount (this raises, and the request stays pending, if estavo-hooks or Paystack refuses), record it
	on the building, log it, erase the stored number and tell the primary owner."""
	data = json.loads(req.payload or "{}")
	building = data["building"]
	from frappe.utils.password import get_decrypted_password

	number = get_decrypted_password(approvals.DOCTYPE, req.name, "payee_account_number", raise_exception=False)
	if not number:
		frappe.throw("The bank account for this request is no longer on file: ask for the payee again.")
	doc = frappe.get_doc("Building", building)
	out = _hooks("POST", "/v1/payee", {"building": building, "business_name": f"{doc.company} - {doc.building_name}"[:100], "bank_code": data["bank_code"],
	                                    "account_number": number, "confirmed_name": data["confirmed_name"],
	                                    "reason": data.get("reason") or f"approved ({req.name})", "by": f"{req.requested_by}, approved by {req.decided_by}"})
	payee = out["payee"]
	frappe.db.set_value("Building", building, {"payee_account_name": payee["account_name"], "payee_account": payee["account"], "payee_status": payee["status"],
	                                           "payee_environment": out.get("environment") or "", "payee_bank_code": payee["bank_code"]}, update_modified=False)
	frappe.get_doc({"doctype": "Building Payee Change", "building": building, "changed_on": frappe.utils.now_datetime(), "changed_by": req.decided_by,
	                "requested_by": req.requested_by, "approved_by": req.decided_by, "approval_request": req.name,
	                "environment": out.get("environment") or "", "previous": data.get("before") or "", "new": label(payee),
	                "reason": data.get("reason") or "first payee"}).insert(ignore_permissions=True)
	_erase_number(req.name)
	tell_owner(doc, payee, req)


def discard(req):
	"""A rejected request: the number waiting with it is erased."""
	_erase_number(req.name)


def owner_email(building) -> str | None:
	primary = next((o["owner"] for o in owners.owners_of(building.name, today()) if o["role"] == "primary"), None)
	email = primary and frappe.db.get_value("Customer", primary, "email_id")
	return email or (building.get("owner_contact") and frappe.db.get_value("Contact", building.owner_contact, "email_id")) or None


def tell_owner(building, payee: dict, req):
	"""The primary owner hears, by e-mail, that the account their rent is paid to was set or changed. (WhatsApp follows with the rental templates:
	nothing is sent on WhatsApp without a template Gabriel has approved for Meta, Q12.)"""
	to = owner_email(building)
	if not to:
		frappe.log_error(title="Rent payee: the primary owner has no e-mail address", message=f"{building.name}, request {req.name}")
		return
	asked, approved = (frappe.db.get_value("User", u, "full_name") or u for u in (req.requested_by, req.decided_by))
	body = (f"<p>The account that rent for <b>{frappe.utils.escape_html(building.building_name)}</b> is paid to has been {'changed' if (json.loads(req.payload or '{}').get('before')) else 'set'}.</p>"
	        f"<p>Account name: <b>{frappe.utils.escape_html(payee['account_name'])}</b><br>Bank: {frappe.utils.escape_html(_bank_name(payee['bank_code']))}<br>"
	        f"Account: {payee['account']} (last four digits shown)<br>Asked by: {frappe.utils.escape_html(asked)}<br>Approved by: {frappe.utils.escape_html(approved)}</p>"
	        "<p>If you did not expect this, contact the estate office straight away.</p>")
	try:
		frappe.sendmail(recipients=[to], subject=f"Rent payee changed for {building.building_name}", message=body)
	except Exception:
		frappe.log_error(title="Rent payee notice to the owner was not sent", message=f"{building.name}, request {req.name}")
