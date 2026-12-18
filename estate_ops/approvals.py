"""Estate President approvals (spec section 10): sensitive actions wait for an Estate President.

* **Waivers and discounts, write-offs, refunds**: above the estate's threshold for that kind (Estate Settings,
  default 0) they wait for approval. A submitted document (a write-off or discount on an invoice, a refund payment)
  is refused at submit until an Approved request exists for it; the requester submits again after approval.
* **Changes to levies and charges** (the estate's default charges, a unit's charge settings, a levy run) always wait.
  A changed document is not saved: its new state is stored on the request and applied when the President approves.
* The President approves or rejects with a reason; a rejection changes nothing; nobody approves their own request;
  ESTAVO Master may approve as well. Every request and decision is kept (Approval Request, never deleted).
"""

import json

import frappe
from frappe import _
from frappe.utils import flt, now_datetime

from estate_ops import roles

DOCTYPE = "Approval Request"
WAIVER, WRITE_OFF, REFUND, CHARGE = "Waiver or discount", "Write-off", "Refund", "Charge change"
THRESHOLD_FIELD = {WAIVER: "approval_threshold_waiver", WRITE_OFF: "approval_threshold_write_off", REFUND: "approval_threshold_refund"}
PENDING, APPROVED, REJECTED, APPLIED = "Pending", "Approved", "Rejected", "Applied"


class SentForApproval(frappe.ValidationError):
	pass


def threshold(company: str | None, kind: str) -> float | None:
	"""None: always needs approval (charge changes)."""
	field = THRESHOLD_FIELD.get(kind)
	if not field:
		return None
	if not company or not frappe.db.exists("Estate Settings", company):
		return 0.0
	return flt(frappe.db.get_value("Estate Settings", company, field))


def needs_approval(kind: str, company: str | None, amount: float | None) -> bool:
	"""Approvals govern what a person does in desk; the platform's own rules (billing runs, settlements, jobs) and the
	Master (bench, console, the Master user) are not held up."""
	if frappe.flags.estavo_approved or frappe.flags.in_install or frappe.flags.in_migrate or frappe.flags.in_import:
		return False
	if getattr(frappe.local, "request", None) is None and not frappe.flags.estavo_test_approvals:
		return False
	from estate_ops import master

	if frappe.session.user == "Administrator" or master.is_master_session():
		return False
	limit = threshold(company, kind)
	return limit is None or flt(amount) > limit


def _create(kind, company, doc, amount, summary, payload=None) -> str:
	req = frappe.get_doc({
		"doctype": DOCTYPE, "kind": kind, "company": company, "reference_doctype": doc.doctype,
		"reference_name": doc.name if not doc.is_new() else "", "amount": flt(amount), "summary": summary[:500],
		"payload": json.dumps(payload, default=str) if payload is not None else "", "status": PENDING,
		"requested_by": frappe.session.user, "requested_on": now_datetime(),
	}).insert(ignore_permissions=True)
	for user in roles.users_with((roles.PRESIDENT,)):
		frappe.get_doc({"doctype": "Notification Log", "for_user": user, "type": "Alert", "document_type": DOCTYPE,
		                "document_name": req.name, "subject": f"Approval needed: {kind}, {summary[:120]}"}).insert(ignore_permissions=True)
	# The request must survive the refusal that follows: nothing of the refused document has been written yet.
	if not frappe.flags.in_test:
		frappe.db.commit()
	return req.name


def gate_submit(doc, kind: str, amount: float, company: str | None, summary: str):
	"""before_submit: refuse until an Approved request exists for this document."""
	if not needs_approval(kind, company, amount):
		return
	approved = frappe.db.get_value(DOCTYPE, {"reference_doctype": doc.doctype, "reference_name": doc.name, "kind": kind,
	                                          "status": APPROVED, "amount": [">=", flt(amount) - 0.005]}, "name")
	if approved:
		frappe.db.set_value(DOCTYPE, approved, "status", APPLIED)
		return
	if not frappe.db.exists(DOCTYPE, {"reference_doctype": doc.doctype, "reference_name": doc.name, "status": PENDING}):
		_create(kind, company, doc, amount, summary)
	frappe.throw(_("Sent to the Estate President for approval ({0}). Submit again once it is approved.").format(kind),
	             SentForApproval, title=_("Waiting for approval"))


def gate_change(doc, kind: str, amount: float | None, company: str | None, summary: str):
	"""validate of a changed document: store its new state on a request instead of saving it."""
	if not needs_approval(kind, company, amount):
		return
	_create(kind, company, doc, amount, summary, payload=doc.as_dict(convert_dates_to_str=True))
	frappe.throw(_("Sent to the Estate President for approval ({0}). Nothing changes until it is approved.").format(kind),
	             SentForApproval, title=_("Waiting for approval"))


def _decider(name: str):
	user = frappe.session.user
	if user == "Guest" or (user != "Administrator" and not ({roles.PRESIDENT, *roles.PLATFORM} & roles.roles_of())):
		frappe.throw(_("Only an Estate President approves this."), frappe.PermissionError)
	req = frappe.get_doc(DOCTYPE, name, for_update=True)
	if req.status != PENDING:
		frappe.throw(_("This request is already {0}.").format(req.status.lower()))
	if req.requested_by == frappe.session.user:
		frappe.throw(_("Nobody approves their own request."), frappe.PermissionError)
	return req


@frappe.whitelist(methods=["POST"])
def approve(name: str, reason: str = "") -> str:
	req = _decider(name)
	req.decided_by, req.decided_on, req.decision_reason = frappe.session.user, now_datetime(), (reason or "")[:500]
	if req.payload:  # a change: apply the stored state now, as approved
		data = json.loads(req.payload)
		frappe.flags.estavo_approved = True
		try:
			doc = frappe.get_doc(data["doctype"], data["name"]) if frappe.db.exists(data["doctype"], data["name"]) else frappe.new_doc(data["doctype"])
			doc.update({k: v for k, v in data.items() if k not in ("modified", "creation", "owner", "modified_by", "docstatus", "idx")})
			doc.flags.ignore_permissions = True
			doc.save()
		finally:
			frappe.flags.estavo_approved = False
		req.status = APPLIED
	else:
		req.status = APPROVED
	req.flags.ignore_permissions = True
	req.save()
	_tell(req)
	return req.status


@frappe.whitelist(methods=["POST"])
def reject(name: str, reason: str) -> str:
	if len((reason or "").strip()) < 3:
		frappe.throw(_("Give a reason."))
	req = _decider(name)
	req.status, req.decided_by, req.decided_on, req.decision_reason = REJECTED, frappe.session.user, now_datetime(), reason[:500]
	req.flags.ignore_permissions = True
	req.save()
	_tell(req)
	return req.status


def _tell(req):
	frappe.get_doc({"doctype": "Notification Log", "for_user": req.requested_by, "type": "Alert", "document_type": DOCTYPE,
	                "document_name": req.name, "subject": f"{req.kind}: {req.status.lower()} by the Estate President"}).insert(ignore_permissions=True)


# --- the sensitive actions ---------------------------------------------------------------------------------------

def sales_invoice_before_submit(doc, method=None):
	if doc.get("write_off_amount"):
		gate_submit(doc, WRITE_OFF, doc.write_off_amount, doc.company, f"write-off of {doc.write_off_amount} on {doc.name} ({doc.customer})")
	discount = flt(doc.get("discount_amount"))
	if doc.get("is_return"):
		discount = max(discount, abs(flt(doc.grand_total)))
	if discount:
		gate_submit(doc, WAIVER, discount, doc.company, f"{'credit note' if doc.get('is_return') else 'discount'} of {discount} on {doc.name} ({doc.customer})")


def payment_entry_before_submit(doc, method=None):
	if doc.payment_type == "Pay" and doc.party_type == "Customer":
		gate_submit(doc, REFUND, doc.paid_amount, doc.company, f"refund of {doc.paid_amount} to {doc.party}")


def _charge_rows(rows, fields):
	return sorted(json.dumps({f: r.get(f) for f in fields}, default=str, sort_keys=True) for r in rows or [])


def estate_settings_validate(doc, method=None):
	"""The estate's default charges (amounts, items, who pays) change only on approval."""
	before = doc.get_doc_before_save()
	if not before:
		return
	fields = ("item", "charge_kind", "unit_type", "amount", "billed_party", "if_unit_vacant")
	if _charge_rows(before.get("default_charges"), fields) != _charge_rows(doc.get("default_charges"), fields):
		gate_change(doc, CHARGE, None, doc.name, "change to the estate's default charges")


def unit_validate(doc, method=None):
	"""A unit's own charge settings (waive, amount override, who pays) are a waiver or a charge change."""
	before = doc.get_doc_before_save()
	if not before:
		return
	fields = ("fee", "billed_party", "amount_override", "waive", "active")
	if _charge_rows(before.get("charge_settings"), fields) != _charge_rows(doc.get("charge_settings"), fields):
		gate_change(doc, CHARGE, None, doc.company, f"change to the charge settings of {doc.name}")


def levy_run_check(run):
	"""Before a levy is run: it needs an approved request (a new charge on many units)."""
	if not needs_approval(CHARGE, run.company, None):
		return
	if frappe.db.exists(DOCTYPE, {"reference_doctype": "Levy Run", "reference_name": run.name, "status": APPROVED}):
		frappe.db.set_value(DOCTYPE, {"reference_doctype": "Levy Run", "reference_name": run.name, "status": APPROVED}, "status", APPLIED)
		return
	if not frappe.db.exists(DOCTYPE, {"reference_doctype": "Levy Run", "reference_name": run.name, "status": PENDING}):
		_create(CHARGE, run.company, run, run.amount, f"levy {run.levy or run.item} of {run.amount} ({run.target})")
	frappe.throw(_("Sent to the Estate President for approval (levy). Run it again once it is approved."), SentForApproval,
	             title=_("Waiting for approval"))
