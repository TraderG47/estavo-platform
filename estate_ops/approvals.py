"""Estate President approvals (spec section 10): sensitive actions wait for an Estate President.

* **Charge and levy definitions** always wait: the estate's charge schedule (amounts, new charges, removed charges),
  a new levy (a levy run), and a unit's own amount raised above the schedule.
* **Waivers and discounts, write-offs, refunds** wait above the estate's threshold for that kind (Estate Settings,
  default 0): a unit's charge waived or overridden below the schedule, a discount or credit note, a write-off, a refund.
* **No approval** (Gabriel, 18 Dec): assigning units to existing charges (adding or removing a unit's charge row, who
  pays it, switching it on or off), the initial set-up at onboarding (an estate's first charge schedule, a new unit's
  first charge rows), and routine occupant changes (move-in, move-out, deputies, household).
A submitted document is refused at submit until an Approved request exists for it; the requester submits again. A
changed document is not saved: its new state is stored on the request and applied when the President approves.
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
RENT_PAYEE = "Rent payee"  # where a building's rent is paid: applied (the subaccount made) only on approval, by estate_ops.rentals.payee
EXIT_BALANCE = "Exit certificate with a balance"  # a certificate of exit issued while money is owed: the Estate President decides, and for a rental business the building's primary owner (rentals/exits.py)
TERMINATE = "Terminate internet service"  # ending a resident's internet service: sent to NETAVO only on approval (netavo/service.py)
RULES = "Approval rules"  # a change that lets more through without approval (a higher limit, announcement approval switched off)
THRESHOLD_FIELD = {WAIVER: "approval_threshold_waiver", WRITE_OFF: "approval_threshold_write_off", REFUND: "approval_threshold_refund"}
RULE_LIMITS = tuple(THRESHOLD_FIELD.values())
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
	if frappe.flags.estavo_approved or frappe.flags.estavo_onboarding or frappe.flags.in_install or frappe.flags.in_migrate or frappe.flags.in_import:
		return False
	if getattr(frappe.local, "request", None) is None and not frappe.flags.estavo_test_approvals:
		return False
	from estate_ops import master

	if frappe.session.user == "Administrator" or master.is_master_session():
		return False
	limit = threshold(company, kind)
	return limit is None or flt(amount) > limit


def _create(kind, company, doc, amount, summary, payload=None, commit=True) -> str:
	req = frappe.get_doc({
		"doctype": DOCTYPE, "kind": kind, "company": company, "reference_doctype": doc.doctype,
		"reference_name": doc.name if not doc.is_new() else "", "amount": flt(amount), "summary": summary[:500],
		"payload": json.dumps(payload, default=str) if payload is not None else "", "status": PENDING,
		"requested_by": frappe.session.user, "requested_on": now_datetime(),
	}).insert(ignore_permissions=True)
	approvers = set(roles.users_with((roles.PRESIDENT,)))
	if _sole_president(frappe.session.user):  # the President's own request has no other President: the Administrators are asked
		approvers |= set(roles.users_with((roles.ADMIN,)))
	for user in sorted(approvers - {frappe.session.user}):
		frappe.get_doc({"doctype": "Notification Log", "for_user": user, "type": "Alert", "document_type": DOCTYPE,
		                "document_name": req.name, "subject": f"Approval needed: {kind}, {summary[:120]}"}).insert(ignore_permissions=True)
	# The request must survive the refusal that follows: nothing of the refused document has been written yet.
	if commit and not frappe.flags.in_test:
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


PRESIDENT_BASIS = "Estate President"
ADMIN_BASIS = "Estate Administrator, for the President"


def _sole_president(user: str) -> bool:
	"""True when `user` holds the President role and is the estate's only enabled President."""
	return roles.PRESIDENT in roles.roles_of(user) and set(roles.users_with((roles.PRESIDENT,))) <= {user}


def _decider(name: str, reason: str = ""):
	"""(request, basis). The approver is always a different person from the requester, even when one person holds both roles. An Estate President
	approves; the one exception is a President's own request in an estate with no other President: an Estate Administrator may approve it, with a
	reason, and that is recorded and told to Flexsource (Gabriel, 26 Dec)."""
	user = frappe.session.user
	if user == "Guest":
		frappe.throw(_("Only an Estate President approves this."), frappe.PermissionError)
	req = frappe.get_doc(DOCTYPE, name, for_update=True)
	if req.status != PENDING:
		frappe.throw(_("This request is already {0}.").format(req.status.lower()))
	if req.requested_by == user:
		frappe.throw(_("Nobody approves their own request."), frappe.PermissionError)
	have = roles.roles_of()
	if user == "Administrator" or ({roles.PRESIDENT, *roles.PLATFORM} & have):
		return req, PRESIDENT_BASIS
	if roles.ADMIN in have and _sole_president(req.requested_by):
		if len((reason or "").strip()) < 3:
			frappe.throw(_("Give a reason: you are approving this for the Estate President."))
		return req, ADMIN_BASIS
	frappe.throw(_("Only an Estate President approves this."), frappe.PermissionError)


def _told_to_flexsource(req, basis: str, outcome: str, reason: str):
	"""An approval given for the President by the Administrator is written to the Master action log and e-mailed to Flexsource."""
	if basis != ADMIN_BASIS:
		return
	from estate_ops import master

	detail = f"{req.kind} ({req.name}): {(req.summary or '')[:200]}. Requested by {req.requested_by}; {outcome} by {frappe.session.user}. Reason: {reason[:300]}"
	master.log_action("Approved for the President by the Administrator" if outcome == "approved" else "Rejected for the President by the Administrator",
	                  target=req.company or "", details=detail)
	to = frappe.conf.get("estavo_alert_email")
	if to:
		try:
			from estate_ops import mailsetup

			frappe.sendmail(recipients=[to], sender=mailsetup.sender("alerts"), subject=f"ESTAVO: a request of the Estate President was {outcome} by an Administrator on {frappe.local.site}",
			                message=detail.replace("\n", "<br>"), now=True)
		except Exception:
			frappe.log_error(title="Approval-for-the-President alert could not be sent", message=detail)


@frappe.whitelist(methods=["POST"])
def approve(name: str, reason: str = "") -> str:
	if frappe.db.get_value(DOCTYPE, name, "kind") == EXIT_BALANCE:
		from estate_ops.rentals import exits

		exits.staff_may_decide()  # in a rental business only the primary owner decides: refused here, with the way to the owner's screen
	req, basis = _decider(name, reason)
	req.decided_by, req.decided_on, req.decision_reason, req.decided_as = frappe.session.user, now_datetime(), (reason or "")[:500], basis
	if req.kind == EXIT_BALANCE:  # the certificate is issued now, with the balance and the recorded reason, or this fails and the request stays pending
		from estate_ops.rentals import exits

		exits.apply_approved(req)
		req.status = APPLIED
	elif req.kind == TERMINATE:  # the termination is sent to NETAVO now, or this fails and the request stays pending
		from estate_ops.netavo import service as netavo

		netavo.apply_approved(req)
		req.status = APPLIED
	elif req.kind == RENT_PAYEE:  # a payment instruction, not a document change: the subaccount is made now, or this fails and the request stays pending
		from estate_ops.rentals import payee

		payee.apply_approved(req)
		req.status = APPLIED
	elif req.payload:  # a change: apply the stored state now, as approved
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
	_told_to_flexsource(req, basis, "approved", reason or "")
	_tell(req)
	return req.status


@frappe.whitelist(methods=["POST"])
def reject(name: str, reason: str) -> str:
	if len((reason or "").strip()) < 3:
		frappe.throw(_("Give a reason."))
	req, basis = _decider(name, reason)
	req.status, req.decided_by, req.decided_on, req.decision_reason, req.decided_as = REJECTED, frappe.session.user, now_datetime(), reason[:500], basis
	if req.kind == RENT_PAYEE:
		from estate_ops.rentals import payee

		payee.discard(req)
	elif req.kind == TERMINATE:
		from estate_ops.netavo import service as netavo

		netavo.discard(req)
	req.flags.ignore_permissions = True
	req.save()
	_told_to_flexsource(req, basis, "rejected", reason)
	_tell(req)
	return req.status


def _tell(req):
	frappe.get_doc({"doctype": "Notification Log", "for_user": req.requested_by, "type": "Alert", "document_type": DOCTYPE,
	                "document_name": req.name, "subject": f"{req.kind}: {req.status.lower()} by the {req.get('decided_as') or PRESIDENT_BASIS}"}).insert(ignore_permissions=True)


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


def loosened_rules(before, doc) -> dict:
	"""The approval rules this save would loosen: {field: new value}. A higher limit lets more through without approval, and switching the
	approval of Estate Office announcements off removes one. Lowering a limit or switching approval on protects more and is not listed."""
	out = {}
	for field in RULE_LIMITS:
		if flt(doc.get(field)) > flt(before.get(field)):
			out[field] = flt(doc.get(field))
	if int(before.get("announcement_requires_approval") or 0) and not int(doc.get("announcement_requires_approval") or 0):
		out["announcement_requires_approval"] = 0
	return out


def estate_settings_validate(doc, method=None):
	"""Estate Settings: (1) a change that LOOSENS the approval rules waits for an Estate President, while one that tightens them applies at
	once: only the loosened fields are held (put back to what they were) and the rest of the save goes through; (2) the estate's charge
	schedule (amounts, new or removed charges) changes only on approval, and its first set-up at onboarding does not wait."""
	before = doc.get_doc_before_save()
	if not before:
		return
	held = loosened_rules(before, doc)
	if held and needs_approval(RULES, doc.name, None):
		for field in held:
			doc.set(field, before.get(field))
		summary = "; ".join(f"{doc.meta.get_label(f)}: {before.get(f)} to {v}" for f, v in held.items())
		_create(RULES, doc.name, doc, None, summary, payload={"doctype": doc.doctype, "name": doc.name, **held}, commit=False)
		frappe.msgprint(_("Sent to the Estate President for approval ({0}). The other changes were saved; these stay as they were until it is approved.").format(summary),
		                title=_("Waiting for approval"), indicator="orange")
	if not before.get("default_charges"):
		return  # initial set-up
	fields = ("item", "charge_kind", "unit_type", "amount", "billed_party", "if_unit_vacant")
	if _charge_rows(before.get("default_charges"), fields) != _charge_rows(doc.get("default_charges"), fields):
		gate_change(doc, CHARGE, None, doc.name, "change to the estate's charge schedule")


def schedule_amount(company: str | None, fee: str, unit_type: str | None) -> float | None:
	"""The schedule's amount for a charge on a unit of this type (None: the charge is not on the schedule)."""
	if not company or not frappe.db.exists("Estate Settings", company):
		return None
	rows = frappe.get_all("Estate Default Charge", filters={"parent": company, "parenttype": "Estate Settings", "item": fee},
	                      fields=["unit_type", "amount"])
	match = [r for r in rows if r.unit_type == unit_type] or rows
	return flt(match[0].amount) if match else None


def unit_validate(doc, method=None):
	"""A unit's own charge rows. Assigning the unit to existing charges (adding or removing a row, who pays, on or off)
	needs no approval. Waiving a charge or overriding it below the schedule is a waiver (threshold); an override above the
	schedule changes the charge's amount, so it always waits. A new unit's first charge rows are its set-up at onboarding
	and do not wait; changes after that do."""
	if doc.is_new():
		return
	before = doc.get_doc_before_save()
	old = {r.fee: r for r in (before.get("charge_settings") if before else [])}
	reduction, raised, what = 0.0, [], []
	for row in doc.get("charge_settings") or []:
		prev = old.get(row.fee)
		was_waived, was_override = (int(prev.waive or 0), flt(prev.amount_override)) if prev else (0, 0.0)
		waive, override = int(row.waive or 0), flt(row.amount_override)
		if (waive, override) == (was_waived, was_override):
			continue
		base = schedule_amount(doc.company, row.fee, doc.get("unit_type"))
		if waive and not was_waived:
			reduction += base if base is not None else flt(was_override)
			what.append(f"{row.fee} waived")
		elif override and override != was_override:
			if base is None or override > base:
				raised.append(f"{row.fee} at {override}")
			else:
				reduction += base - override
				what.append(f"{row.fee} at {override} instead of {base}")
	if raised:
		gate_change(doc, CHARGE, None, doc.company, f"{doc.name}: charge raised above the schedule ({', '.join(raised)})")
	elif what:
		gate_change(doc, WAIVER, reduction, doc.company, f"{doc.name}: {', '.join(what)} (monthly reduction {reduction:g})")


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
