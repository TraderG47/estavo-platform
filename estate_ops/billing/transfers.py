"""Money on the move-out date (move-in/out addendum §3 Step 2, rules 3 and 4).

* A debit balance moves to the unit's owner: one Journal Entry, party to party, crediting the tenant's invoices and
  debiting the owner's Customer on the same receivable account.
* A credit balance leaves the tenant's account into "Refunds Payable – Former Residents", to be paid out within N
  working days. No bank account number is asked for or stored.

An owner's transferred debt is a Journal Entry, not an invoice, so every place that shows or collects what a Customer
owes asks `open_debts` as well as the invoices."""

import frappe

from estate_ops import branding
from frappe import _
from frappe.utils import add_days, add_months, flt, formatdate, get_first_day, getdate, today

from estate_ops.billing import credit as credit_mod
from estate_ops.payments import service_user
from estate_ops.portal import self_dealing
from estate_ops.utils import lifecycle, system_user
from estate_ops.utils.money import naira

TRANSFER, REFUND = "enable_tenant_debt_transfer", "enable_credit_refund"
REFUNDS_ACCOUNT = "Refunds Payable – Former Residents"
DUE, PAID = "Due", "Paid"
RECORD_ROLES = {"Finance Office", "Estate Administrator", "System Manager"}


# -- what an owner owes by Journal Entry --------------------------------------------------------------


def open_debts(customer: str, unit: str = None, company: str = None) -> list:
	"""Transferred tenant debts this Customer still owes, shaped like open invoices."""
	if not customer:
		return []
	rows = frappe.db.sql(
		"""select je.name, je.company, je.posting_date, jea.unit, sum(jea.debit_in_account_currency) grand_total
		from `tabJournal Entry` je
		join `tabJournal Entry Account` jea on jea.parent = je.name
		join `tabMove Out Request` m on m.debt_journal_entry = je.name
		where je.docstatus = 1 and jea.party_type = 'Customer' and jea.party = %s and jea.debit_in_account_currency > 0
		group by je.name, je.company, je.posting_date, jea.unit order by je.posting_date, je.name""",
		customer,
		as_dict=True,
	)
	out = []
	for row in rows:
		if (unit and row.unit != unit) or (company and row.company != company):
			continue
		owed = flt(frappe.db.sql(
			"""select sum(amount) from `tabPayment Ledger Entry` where delinked = 0 and party_type = 'Customer' and party = %s
			and against_voucher_type = 'Journal Entry' and against_voucher_no = %s""",
			(customer, row.name),
		)[0][0], 2)
		if owed > 0:
			row.update(outstanding_amount=owed, due_date=get_first_day(add_months(row.posting_date, 1)), charge_kind="Estate",
				doctype="Journal Entry")
			out.append(row)
	return out


def owed_by_journal(customer: str, unit: str = None) -> float:
	return sum(flt(d.outstanding_amount) for d in open_debts(customer, unit=unit))


# -- the tenant's position -------------------------------------------------------------------------


def _invoices(customer: str, company: str) -> list:
	return frappe.db.sql(
		"""select name, debit_to, outstanding_amount from `tabSales Invoice`
		where customer = %s and company = %s and docstatus = 1 and is_return = 0 and outstanding_amount > 0
		order by due_date, name""",
		(customer, company),
		as_dict=True,
	)


def net_balance(customer: str, company: str) -> float:
	"""Positive: the household owes. Negative: it is in credit."""
	if not customer:
		return 0.0
	return flt(sum(flt(i.outstanding_amount) for i in _invoices(customer, company)) - credit_mod.credit(customer), 2)


def transfer_target(doc) -> str | None:
	"""The owner's Customer a departing household's debt would move to, or None if it stays with them."""
	from estate_ops.utils import billing

	if doc.move_type != "Household" or doc.short_let or not doc.customer or not lifecycle.is_enabled(doc.company, TRANSFER):
		return None
	unit = frappe.db.get_value("Unit", doc.unit, ["building", "owner_occupied"], as_dict=True)
	block = frappe.db.get_value("Building", unit.building, "block")
	if block and not frappe.db.get_value("Block", block, "requires_landlord_clearance"):
		return None
	owner = billing.owner_customer(doc.unit)
	return owner if owner and owner != doc.customer else None


def _stays_elsewhere(doc) -> bool:
	return bool(frappe.db.exists("Unit", {"occupant": doc.customer, "name": ["!=", doc.unit]}))


def working_days_after(company: str, day, number: int):
	holiday_list = frappe.db.get_value("Company", company, "default_holiday_list")
	holidays = set()
	if holiday_list:
		holidays = {getdate(d) for d in frappe.get_all("Holiday", filters={"parent": holiday_list}, pluck="holiday_date")}
	day, left = getdate(day), int(number)
	while left > 0:
		day = getdate(add_days(day, 1))
		if day.weekday() < 5 and day not in holidays:
			left -= 1
	return day


def refund_due_date(doc):
	return working_days_after(doc.company, doc.expected_date, lifecycle.value(doc.company, "refund_due_working_days"))


def balance_line(doc) -> str | None:
	"""The exit form's balance line while the move-out has not yet taken effect, or None to keep the plain wording."""
	if doc.move_type != "Household" or not doc.customer:
		return None
	net = net_balance(doc.customer, doc.company)
	if net > 0 and transfer_target(doc) and not _stays_elsewhere(doc):
		return f"Owed: {naira(net)}, to be transferred to the landlord's account on {formatdate(doc.expected_date, 'd MMM yyyy')}"
	if net < 0 and lifecycle.is_enabled(doc.company, REFUND) and not _stays_elsewhere(doc):
		return refund_line(doc, -net, refund_due_date(doc))
	return None


def refund_line(doc, amount, due) -> str:
	days = lifecycle.value(doc.company, "refund_due_working_days")
	return (f"Refund due to you: {naira(amount)}, to be paid by {formatdate(due, 'd MMM yyyy')} ({days} working days). "
		"The estate's finance office will contact you to agree the account.")


# -- posting ----------------------------------------------------------------------------------------


def ensure_refunds_account(company: str) -> str:
	from estate_ops.billing.setup import _ensure_liability_account

	return _ensure_liability_account(company, frappe.db.get_value("Company", company, "abbr"), REFUNDS_ACCOUNT)


def _post(company, rows, remark, voucher_type="Journal Entry", **extra) -> str:
	"""Post as the system: no role needs Journal Entry rights to move out a household."""
	with system_user.acting_as("Administrator"):
		entry = frappe.get_doc({"doctype": "Journal Entry", "voucher_type": voucher_type, "company": company,
			"posting_date": today(), "user_remark": remark, "accounts": rows, **extra})
		entry.flags.ignore_permissions = True
		entry.insert()
		entry.submit()
	return entry.name


def _tags(doc) -> dict:
	return {"unit": doc.unit, "building": frappe.db.get_value("Unit", doc.unit, "building"),
		"cost_center": frappe.get_cached_value("Company", doc.company, "cost_center")}


def settle_on_departure(doc):
	"""Called once, when a move-out takes effect. Never posts twice for the same request."""
	if doc.move_type != "Household" or not doc.customer or doc.debt_journal_entry or doc.refund_journal_entry:
		return
	if _stays_elsewhere(doc):
		return
	credit_mod.apply_credit(doc.customer, doc.company)
	net = net_balance(doc.customer, doc.company)
	if net > 0:
		owner = transfer_target(doc)
		if owner:
			_transfer_debt(doc, owner)
	elif net < 0 and lifecycle.is_enabled(doc.company, REFUND):
		_book_refund(doc, -net)


def _transfer_debt(doc, owner):
	from erpnext.accounts.party import get_party_account

	invoices = _invoices(doc.customer, doc.company)
	total = flt(sum(flt(i.outstanding_amount) for i in invoices), 2)
	tags = _tags(doc)
	rows = [{"account": i.debit_to, "party_type": "Customer", "party": doc.customer, "credit_in_account_currency": i.outstanding_amount,
		"reference_type": "Sales Invoice", "reference_name": i.name, **tags} for i in invoices]
	rows.append({"account": get_party_account("Customer", owner, doc.company), "party_type": "Customer", "party": owner,
		"debit_in_account_currency": total, **tags})
	entry = _post(doc.company, rows, f"Transferred from former tenant {doc.person_name} on move-out, {doc.name}")
	_let_the_gateway_read(entry)
	line = f"Owed: {naira(total)}, transferred to the landlord's account ({entry})"
	doc.db_set({"debt_journal_entry": entry, "debt_amount": total, "debt_owner": owner, "balance_line": line})
	frappe.db.set_value("Customer", doc.customer, {"estate_former_resident_debt": 0, "disabled": 1})
	credit_mod.apply_credit(owner, doc.company)
	_tell_owner(doc, owner, total)


def _let_the_gateway_read(entry: str):
	"""An online payment of this debt refers to this Journal Entry, so the payment service user must read it. Only it:
	the role gets no access to other Journal Entries."""
	if frappe.db.exists("User", service_user.USER):
		frappe.share.add_docshare("Journal Entry", entry, service_user.USER, read=1, flags={"ignore_share_permission": True})


def _tell_owner(doc, owner, total):
	from estate_ops.portal import moveout

	moveout.tell_owner(
		doc, "moveout_debt_transfer", [doc.unit_address, naira(total)], "A former tenant's balance is now on your account",
		f"Estate notice: an unpaid balance for {doc.unit_address} of {naira(total)} has been moved to your account "
		"following the tenant's move-out. Send BALANCE to see your account.",
	)


def _book_refund(doc, amount):
	from erpnext.accounts.party import get_party_account

	amount = flt(amount, 2)
	refunds = ensure_refunds_account(doc.company)
	tags = _tags(doc)
	due = refund_due_date(doc)
	rows = [
		{"account": get_party_account("Customer", doc.customer, doc.company), "party_type": "Customer", "party": doc.customer,
			"debit_in_account_currency": amount, **tags},
		{"account": refunds, "credit_in_account_currency": amount, **tags},
	]
	entry = _post(doc.company, rows, f"Refund due to former resident {doc.person_name}, {doc.name}")
	credit_mod.apply_credit(doc.customer, doc.company)  # settle the advance against the refund entry
	doc.db_set({"refund_journal_entry": entry, "credit_amount": amount, "refund_due_date": due, "refund_status": DUE,
		"balance_line": refund_line(doc, amount, due)})
	frappe.db.set_value("Customer", doc.customer, {"disabled": 1, "estate_former_resident_debt": 0})
	_notify_accountants(doc)
	_notify_former_tenant(doc)


# -- telling people -----------------------------------------------------------------------------------


def accountants(company: str) -> list:
	users = frappe.db.sql(
		"""select distinct u.name from `tabUser` u join `tabHas Role` r on r.parent = u.name and r.parenttype = 'User'
		where u.enabled = 1 and u.user_type = 'System User' and r.role = 'Finance Office' and u.name != 'Administrator'
		and (ifnull(u.estate_company, '') in ('', %s))""",
		company,
		pluck=True,
	)
	return sorted(users)


def _todo_text(doc) -> str:
	return (f"Refund {naira(doc.credit_amount)} to former resident {doc.person_name} ({doc.unit_address}) by "
		f"{formatdate(doc.refund_due_date, 'd MMM yyyy')}")


def _mail_staff(doc, users, subject):
	if not users:
		return
	try:
		frappe.sendmail(recipients=users, subject=subject, reference_doctype=doc.doctype, reference_name=doc.name,
			message=f"<p>{frappe.utils.escape_html(_todo_text(doc))}.</p><p>Move-out {doc.name}. Record the payment there with the bank reference.</p>")
	except Exception:
		frappe.log_error(title="Refund email not sent", message=doc.name)


def _notify_accountants(doc):
	users = accountants(doc.company)
	for user in users:
		frappe.get_doc({"doctype": "ToDo", "allocated_to": user, "description": _todo_text(doc), "date": doc.refund_due_date,
			"reference_type": doc.doctype, "reference_name": doc.name, "priority": "High"}).insert(ignore_permissions=True)
	_mail_staff(doc, users, _todo_text(doc))
	if not users:
		frappe.log_error(title="Refund due but no Finance Office to tell", message=doc.name)


def _notify_former_tenant(doc):
	from estate_ops.email_filter import is_placeholder_email

	email = frappe.db.get_value("Contact", doc.contact, "email_id")
	if not email or is_placeholder_email(email):
		return
	try:
		frappe.sendmail(recipients=[email], subject=f"Your refund from {branding.estate_name()}",
			message=f"<p>{frappe.utils.escape_html(refund_line(doc, doc.credit_amount, doc.refund_due_date))}</p>")
	except Exception:
		frappe.log_error(title="Refund email to former resident not sent", message=doc.name)


def remind_refunds():
	"""Daily: a reminder 2 working days before the due date, then every day once overdue."""
	day = getdate(today())
	for name in frappe.get_all("Move Out Request", filters={"refund_status": DUE}, pluck="name"):
		doc = frappe.get_doc("Move Out Request", name)
		if str(doc.refund_reminded_on or "") == str(day):
			continue
		due = getdate(doc.refund_due_date)
		soon = day < due and working_days_after(doc.company, day, 2) >= due and not doc.refund_reminded_on
		if not (soon or day > due):
			continue
		from estate_ops.whatsapp import notify

		if notify.enabled(doc.company):  # an automated reminder: held while the master switch is off
			_mail_staff(doc, accountants(doc.company), ("OVERDUE: " if day > due else "Due soon: ") + _todo_text(doc))
		else:
			notify._log("refund_reminder", notify.SUPPRESSED, "Email", (doc.doctype, doc.name), None)
		doc.db_set("refund_reminded_on", day, update_modified=False)
	frappe.db.commit()


# -- paying the refund ---------------------------------------------------------------------------------


@frappe.whitelist()
def record_refund_paid(name: str, reference_no: str, paid_on: str, paid_from: str, amount=None):
	"""The finance manager records the payout: debit Refunds Payable, credit the bank. Not switched off with the
	process: a refund already owed can always be recorded."""
	if not RECORD_ROLES & set(frappe.get_roles()):
		frappe.throw(_("Only the Finance Office can record a refund."), frappe.PermissionError)
	doc = frappe.get_doc("Move Out Request", name, for_update=True)
	if doc.refund_status != DUE:
		frappe.throw(_("There is no refund waiting to be paid on this request."))
	reference_no = (reference_no or "").strip()
	if not reference_no:
		frappe.throw(_("The bank transfer reference is required."))
	if amount not in (None, "") and abs(flt(amount) - flt(doc.credit_amount)) >= 0.01:
		frappe.throw(_("Record the whole refund of {0}.").format(naira(doc.credit_amount)))
	if not paid_on or getdate(paid_on) > getdate(today()):
		frappe.throw(_("Give the date the money was sent (not in the future)."))
	account = frappe.db.get_value("Account", paid_from, ["company", "account_type", "is_group"], as_dict=True)
	if not account or account.company != doc.company or account.is_group or account.account_type not in ("Bank", "Cash"):
		frappe.throw(_("Choose a bank or cash account of the estate."))
	self_dealing.check("Record refund paid", [doc.customer], doc.doctype, doc.name)
	tags = _tags(doc)
	rows = [
		{"account": ensure_refunds_account(doc.company), "debit_in_account_currency": doc.credit_amount, **tags},
		{"account": paid_from, "credit_in_account_currency": doc.credit_amount, **tags},
	]
	with system_user.acting_as("Administrator"):
		entry = frappe.get_doc({"doctype": "Journal Entry", "voucher_type": "Bank Entry", "company": doc.company,
			"posting_date": getdate(paid_on), "cheque_no": reference_no[:140], "cheque_date": getdate(paid_on),
			"user_remark": f"Refund paid to former resident {doc.person_name}, {doc.name}", "accounts": rows})
		entry.flags.ignore_permissions = True
		entry.insert()
		entry.submit()
	doc.db_set({"refund_status": PAID, "refund_paid_on": getdate(paid_on), "refund_reference": reference_no[:140],
		"refund_payment_entry": entry.name, "refund_recorded_by": frappe.session.user})
	for todo in frappe.get_all("ToDo", filters={"reference_type": doc.doctype, "reference_name": doc.name, "status": "Open"}, pluck="name"):
		frappe.db.set_value("ToDo", todo, "status", "Closed")
	frappe.db.commit()
	return {"entry": entry.name}
