"""Rent module R2a: rent agreements (leases) and their documents (rent spec section 4 and 5).

* A lease belongs to one lettable unit and has one or more renters; the first is the **lead renter**, who is billed.
* Frequency is monthly, quarterly, half-yearly or yearly (each client chooses which it offers), always in advance; one invoice never covers more than 12 months.
* **One live lease per unit on any date**: Active, Expiring and Notice served leases may not overlap; a Draft is not live until it is activated.
* **Status** changes only through the functions here (activate, renew, the daily roll), never by editing the field.
* **After activation** the unit, dates, frequency and rent are not edited on the form: dates and frequency change only through `change_terms` with a reason, each logged;
  the rent changes only through a rent review (R4).
* **Activation** needs a signed agreement uploaded (a per-client switch, on by default). The deposit and the agency and legal fees are recorded, never billed.
* **Documents** are private, typed and versioned: an upload of the same type supersedes the earlier one and never overwrites it; nothing is deleted. A renter's ID
  document is for the Estate President and Administrator only.
* **Renewal** is a new linked lease, so each term stays exactly as signed."""
import frappe
from frappe import _
from frappe.utils import add_days, date_diff, getdate, now_datetime, today

from estate_ops import roles
from estate_ops.rentals import owners, schedule

LEASE, DOCUMENT, CHANGE_LOG = "Lease", "Lease Document", "Lease Change Log"
DRAFT, ACTIVE, EXPIRING, NOTICE, RENEWED, EXPIRED, ENDED = "Draft", "Active", "Expiring", "Notice served", "Renewed", "Expired", "Ended"
LIVE = (ACTIVE, EXPIRING, NOTICE)
FREQUENCIES = {"Monthly": 1, "Quarterly": 3, "Half-yearly": 6, "Yearly": 12}  # months a period covers
SETTING = {"Monthly": "rent_offer_monthly", "Quarterly": "rent_offer_quarterly", "Half-yearly": "rent_offer_half_yearly", "Yearly": "rent_offer_yearly"}
LEAD_DAYS = {"Monthly": 7, "Quarterly": 14, "Half-yearly": 21, "Yearly": 30}
EXPIRING_WINDOW = {"Monthly": 14, "Quarterly": 30, "Half-yearly": 60, "Yearly": 90}  # days before the end that a lease shows as Expiring
LOCKED_AFTER_ACTIVATION = ("unit", "start_date", "end_date", "rent_frequency", "rent_amount")
CHANGEABLE = ("start_date", "end_date", "rent_frequency")
STAFF = (roles.PRESIDENT, roles.ADMIN, roles.OFFICE)
ID_ROLES = (roles.PRESIDENT, roles.ADMIN)  # the only staff who see a renter's ID document
SIGNED, RENTER_ID = "Signed agreement", "Renter ID"
ALLOWED = {DRAFT: {ACTIVE}, ACTIVE: {EXPIRING, NOTICE, RENEWED, EXPIRED, ENDED}, EXPIRING: {ACTIVE, NOTICE, RENEWED, EXPIRED, ENDED},
           NOTICE: {ACTIVE, EXPIRING, ENDED, EXPIRED, RENEWED}, EXPIRED: {RENEWED, ENDED}, RENEWED: set(), ENDED: set()}


def _setting(company: str, field: str):
	return frappe.db.get_value("Estate Settings", company, field)


def offered(company: str) -> list:
	return [f for f, field in SETTING.items() if _setting(company, field)]


def needs_signed_agreement(company: str) -> bool:
	value = _setting(company, "lease_needs_signed_agreement")
	return True if value is None else bool(int(value))


def lead_days(lease) -> int:
	return int(lease.invoice_lead_days) if lease.get("invoice_lead_days") not in (None, "") else LEAD_DAYS[lease.rent_frequency]


# -- validation ---------------------------------------------------------------------------------------------------------------------------
def overlapping(lease) -> list:
	"""The other live leases of the unit whose dates overlap this one's (a lease this one renews is not counted: it hands over on activation)."""
	rows = frappe.get_all(LEASE, filters={"unit": lease.unit, "status": ["in", LIVE], "name": ["!=", lease.name or ""]}, fields=["name", "start_date", "end_date"])
	skip = lease.get("renewed_from")
	return [r.name for r in rows if r.name != skip and getdate(r.start_date) <= getdate(lease.end_date) and getdate(lease.start_date) <= getdate(r.end_date)]


def validate(lease):
	if not owners.enabled(lease.company):
		frappe.throw(_("Rentals are not switched on for this estate."))
	unit = frappe.get_doc("Unit", lease.unit)
	if not unit.get("lettable"):
		frappe.throw(_("{0} is not marked lettable.").format(unit.name))
	if getdate(lease.end_date) <= getdate(lease.start_date):
		frappe.throw(_("The lease must end after it starts."))
	if float(lease.rent_amount or 0) <= 0:
		frappe.throw(_("The rent must be more than nothing."))
	for field in ("grace_days", "invoice_lead_days"):
		if lease.get(field) not in (None, "") and int(lease.get(field)) < 0:
			frappe.throw(_("{0} cannot be negative.").format(lease.meta.get_label(field)))
	if lease.rent_frequency not in FREQUENCIES or FREQUENCIES[lease.rent_frequency] > 12:
		frappe.throw(_("One invoice never covers more than 12 months."))
	before = lease.get_doc_before_save()
	if (not before or before.rent_frequency != lease.rent_frequency or before.status == DRAFT) and lease.rent_frequency not in offered(lease.company):
		frappe.throw(_("This estate does not offer {0} rent.").format(lease.rent_frequency.lower()))
	if lease.get("invoice_lead_days") in (None, ""):
		lease.invoice_lead_days = LEAD_DAYS[lease.rent_frequency]
	rows = lease.get("renters") or []
	if not rows:
		frappe.throw(_("A lease needs at least one renter."))
	names = [r.customer for r in rows]
	if len(set(names)) != len(names):
		frappe.throw(_("The same renter is listed twice."))
	for i, r in enumerate(rows):
		r.is_lead = 1 if i == 0 else 0
	lease.billing_customer = names[0]
	if before:
		_status_guard(lease, before)
		if before.status != DRAFT and not lease.flags.terms_change:
			changed = [lease.meta.get_label(f) for f in LOCKED_AFTER_ACTIVATION if _differs(before.get(f), lease.get(f))]
			if changed:
				frappe.throw(_("{0} cannot be edited after the lease has started. Dates and frequency change with a reason (Change terms); the rent changes through a rent review.").format(", ".join(changed)))
	if lease.status in LIVE or lease.flags.activating:
		clash = overlapping(lease)
		if clash:
			frappe.throw(_("{0} already has a lease for those dates ({1}).").format(lease.unit, ", ".join(clash)))


def _differs(a, b) -> bool:
	return str(a or "") != str(b or "")


def _status_guard(lease, before):
	if lease.status == before.status:
		return
	if not lease.flags.status_change or lease.status not in ALLOWED.get(before.status, set()):
		frappe.throw(_("A lease's status changes only through its own actions, not by editing it ({0} to {1}).").format(before.status, lease.status))


def _change_status(lease, status: str):
	lease.flags.status_change = True
	lease.status = status


# -- actions ------------------------------------------------------------------------------------------------------------------------------
def _staff():
	roles.require(STAFF, _("Only the Estate President, Administrator or Estate Office handle leases."))


def signed_agreement(lease_name: str):
	return frappe.db.get_value(DOCUMENT, {"lease": lease_name, "doc_type": SIGNED, "superseded": 0}, "name")


@frappe.whitelist(methods=["POST"])
def activate(name: str) -> str:
	_staff()
	lease = frappe.get_doc(LEASE, name)
	if lease.status != DRAFT:
		frappe.throw(_("Only a draft lease is activated."))
	if needs_signed_agreement(lease.company) and not signed_agreement(name):
		frappe.throw(_("Upload the signed agreement to this lease first."))
	schedule.require_whole_term(lease)
	lease.flags.activating = True
	_change_status(lease, ACTIVE)
	lease.activated_on, lease.activated_by = now_datetime(), frappe.session.user
	lease.save(ignore_permissions=True)  # the role was checked above
	schedule.rebuild(lease)
	if lease.get("renewed_from"):  # the term this one continues is now Renewed
		old = frappe.get_doc(LEASE, lease.renewed_from)
		if old.status in (ACTIVE, EXPIRING, NOTICE, EXPIRED):
			_change_status(old, RENEWED)
			old.renewed_to = lease.name
			old.flags.terms_change = True
			old.save(ignore_permissions=True)
	return lease.status


@frappe.whitelist(methods=["POST"])
def change_terms(name: str, field: str, value: str, reason: str) -> str:
	"""Move a start or end date, or change the frequency, of a lease that has started: only with a reason, and logged."""
	_staff()
	if field not in CHANGEABLE:
		frappe.throw(_("Only the dates and the frequency change this way; the rent changes through a rent review."))
	if len((reason or "").strip()) < 3:
		frappe.throw(_("Give a reason."))
	lease = frappe.get_doc(LEASE, name)
	if lease.status in (RENEWED, ENDED):
		frappe.throw(_("This lease has ended."))
	old = lease.get(field)
	if field in ("rent_frequency", "start_date") and schedule.billed(name):
		frappe.throw(_("Rent has been invoiced on this lease: the frequency and the start date can no longer change, because the periods are anchored to the start date."))
	lease.flags.terms_change = True
	lease.set(field, value)
	if lease.status in LIVE and field != "end_date" or (field == "end_date" and getdate(value) > getdate(old)):
		schedule.require_whole_term(lease)  # a later end must fit whole periods; an earlier end (the renter leaves early) keeps the period it is in
	lease.save(ignore_permissions=True)
	if lease.status in LIVE + (EXPIRED,):
		schedule.rebuild(lease)
	frappe.get_doc({"doctype": CHANGE_LOG, "lease": name, "field": lease.meta.get_label(field), "old_value": str(old or ""), "new_value": str(value),
	                "reason": reason.strip(), "changed_by": frappe.session.user, "changed_on": now_datetime()}).insert(ignore_permissions=True)
	return "changed"


@frappe.whitelist(methods=["POST"])
def set_dispute(name: str, open: int, note: str) -> str:
	"""Mark a lease as in dispute (or clear it), with a note, logged. While a dispute is open the renters' ID images are not deleted."""
	_staff()
	if len((note or "").strip()) < 3:
		frappe.throw(_("Say what the dispute is, or why it is closed."))
	before = frappe.db.get_value(LEASE, name, "dispute_open")
	if before is None:
		frappe.throw(_("There is no such lease."))
	new = 1 if int(open) else 0
	frappe.db.set_value(LEASE, name, {"dispute_open": new, "dispute_note": note.strip()})
	frappe.get_doc({"doctype": CHANGE_LOG, "lease": name, "field": "Dispute open", "old_value": str(int(before or 0)), "new_value": str(new), "reason": note.strip(),
	                "changed_by": frappe.session.user, "changed_on": now_datetime()}).insert(ignore_permissions=True)
	return "open" if new else "cleared"


@frappe.whitelist(methods=["POST"])
def renew(name: str, start_date: str, end_date: str, rent_amount: float | None = None, rent_frequency: str | None = None) -> str:
	"""A new Draft lease that continues this one. The old lease becomes Renewed when the new one is activated."""
	_staff()
	return make_renewal(name, start_date, end_date, rent_amount, rent_frequency)


def make_renewal(name: str, start_date: str, end_date: str, rent_amount: float | None = None, rent_frequency: str | None = None) -> str:
	"""The work of `renew`, without the role check (an accepted renewal offer makes the Draft for staff to confirm)."""
	old = frappe.get_doc(LEASE, name)
	if old.status not in (ACTIVE, EXPIRING, NOTICE, EXPIRED):
		frappe.throw(_("Only a lease that is running, or has run out, is renewed."))
	if frappe.db.exists(LEASE, {"renewed_from": name, "status": ["!=", ENDED]}):
		frappe.throw(_("This lease already has a renewal."))
	if getdate(start_date) <= getdate(old.start_date):
		frappe.throw(_("The renewal must start after the lease it renews."))
	new = frappe.copy_doc(old)
	new.update({"status": DRAFT, "start_date": start_date, "end_date": end_date, "renewed_from": name, "renewed_to": None, "activated_on": None, "activated_by": None})
	from estate_ops.rentals import reviews

	new.rent_amount = rent_amount or reviews.rent_for(old, start_date)  # the renewal continues at the rent now in force unless a rent is given
	if rent_frequency:
		new.rent_frequency = rent_frequency
	new.invoice_lead_days = None
	new.insert(ignore_permissions=True)
	return new.name


def daily():
	"""A live lease with no rent schedule (activated before the schedule existed) gets one. Active leases show as Expiring inside their window, and run out (Expired) the day after they end unless renewed. Scheduled work goes on whatever the licence."""
	day = getdate(today())
	for name in frappe.get_all(LEASE, filters={"status": ["in", LIVE]}, pluck="name"):
		if not frappe.db.exists(schedule.ROW, {"lease": name}):
			try:
				schedule.rebuild(frappe.get_doc(LEASE, name))
			except Exception:
				frappe.log_error(title="Rent schedule could not be made", message=name)
	for row in frappe.get_all(LEASE, filters={"status": ["in", (ACTIVE, EXPIRING)]}, fields=["name"]):
		lease = frappe.get_doc(LEASE, row.name)
		if getdate(lease.end_date) < day:
			target = EXPIRED
		elif lease.status == ACTIVE and date_diff(lease.end_date, day) <= EXPIRING_WINDOW[lease.rent_frequency]:
			target = EXPIRING
		else:
			continue
		_change_status(lease, target)
		lease.flags.terms_change = True
		lease.save(ignore_permissions=True)


# -- documents ----------------------------------------------------------------------------------------------------------------------------
def document_validate(doc):
	lease = frappe.get_doc(LEASE, doc.lease)
	if not owners.enabled(lease.company):
		frappe.throw(_("Rentals are not switched on for this estate."))
	if doc.file and not str(doc.file).startswith("/private/"):
		frappe.throw(_("A lease document must be a private file."))
	if doc.doc_type == SIGNED and not doc.signed_on:
		frappe.throw(_("Say when the agreement was signed."))
	if doc.is_new():
		earlier = frappe.get_all(DOCUMENT, filters={"lease": doc.lease, "doc_type": doc.doc_type}, fields=["name", "version"], order_by="version desc")
		doc.version = (earlier[0].version if earlier else 0) + 1
		doc.uploaded_by, doc.uploaded_on = frappe.session.user, now_datetime()
		doc.superseded = 0
		doc.flags.supersede = [r.name for r in earlier]
	else:
		before = doc.get_doc_before_save()
		if before and any(_differs(before.get(f), doc.get(f)) for f in ("lease", "doc_type", "file", "signed_on", "version", "uploaded_by")) and not doc.flags.supersede_mark:
			frappe.throw(_("A stored document is never changed: upload a new version."))


def mark_superseded(doc, method=None):
	for name in doc.flags.get("supersede") or []:
		frappe.db.set_value(DOCUMENT, name, "superseded", 1, update_modified=False)


def document_has_permission(doc, ptype=None, user=None, debug=False):
	from estate_ops import services

	if not services.has_permission(doc, ptype, user):
		return False
	if not isinstance(doc, str) and doc.get("doc_type") == RENTER_ID and not roles.has_any(ID_ROLES, user or frappe.session.user):
		return False
	return True  # no objection (Frappe reads None as a refusal)


def document_query(user=None, doctype=None):
	from estate_ops import services

	if services.query_rentals(user) == "1=0":
		return "1=0"
	if roles.has_any(ID_ROLES, user or frappe.session.user):
		return None
	return f"`tabLease Document`.`doc_type` != '{RENTER_ID}'"
