"""Rent module R2b: renter registration (rent spec 17.3, 17.4, 17.8).

* **An invitation, not an open form.** Staff invite a prospective renter for one lettable unit. The link is random, stored only as a hash, valid 7 days, and works until the
  registration is submitted (then it is spent). No public sign-up.
* **The renter confirms a one-time code** before anything is saved (10 minutes, 5 wrong tries, single use). Delivery goes through `deliver_code`: e-mail today; the phone
  channel follows the rental WhatsApp templates (Q12), and nothing is sent on WhatsApp without an approved template.
* **Consents** are separate, each with its time, IP address and the privacy-notice version: tenancy processing, NIN verification, and (when a guarantor or previous landlord is
  named) contacting them. The NIN is collected only to be verified, so its consent is required.
* **The NIN** is kept encrypted only until the provider has answered, then erased; afterwards only the last four digits, the result, the reference, the date and the name the
  register holds remain. A provider that is down leaves "NIN check pending", retried daily, and never approves anything.
* **ID images** are private files attached to Renter ID File, which no estate role can read: they are served only by `view_id` to the President and Administrator, and every
  view is logged in Renter ID View.
* **Review:** Submitted -> Under review -> Approved or Rejected (with a reason). The primary owner must agree before approval unless the estate switched that off. Approval
  makes the renter (a Customer and Contact), ready for a lease. A rejected application is deleted 90 days after the decision, with its images."""
import hashlib
import re
import secrets

import frappe
from frappe import _
from frappe.utils import add_days, add_to_date, date_diff, get_datetime, getdate, now_datetime, today

from estate_ops import roles
from estate_ops.rentals import owners, verification

APP, ID_FILE, ID_VIEW = "Renter Application", "Renter ID File", "Renter ID View"
INVITED, SUBMITTED, REVIEW, APPROVED, REJECTED, EXPIRED, WITHDRAWN = "Invited", "Submitted", "Under review", "Approved", "Rejected", "Expired", "Withdrawn"
STAFF = (roles.PRESIDENT, roles.ADMIN, roles.OFFICE)
ID_ROLES = (roles.PRESIDENT, roles.ADMIN)
INVITE_DAYS, CODE_MINUTES, CODE_TRIES, REJECTED_KEEP_DAYS = 7, 10, 5, 90
TENANCY, NIN_CONSENT, CONTACT_CONSENT = "Tenancy processing", "NIN verification", "Contacting previous landlord and guarantor"
SIDES = ("Front", "Back", "Selfie")
ID_TYPES = ("Driver's licence", "International passport", "Voter's card", "NIN slip")
MAX_BYTES = 5 * 1024 * 1024
MAGIC = (b"\xff\xd8\xff", b"\x89PNG", b"%PDF")
REQUIRED = {"full_name": "your full name as on your ID", "date_of_birth": "your date of birth", "phone": "your phone number", "email": "your e-mail address",
	"nin": "your NIN", "address": "your current or last address", "occupation": "your occupation", "kin_name": "a next of kin", "kin_phone": "your next of kin's phone",
	"id_type": "the kind of ID you will upload"}
FIELDS = ("full_name", "date_of_birth", "phone", "email", "address", "years_at_address", "prev_landlord_name", "prev_landlord_phone", "occupation", "employer", "work_address",
	"kin_name", "kin_relationship", "kin_phone", "adults", "children", "guarantor_name", "guarantor_phone", "guarantor_address", "guarantor_occupation", "id_type")
INVALID = "This link is not valid. Ask the estate office for a new one."


def _hash(value: str) -> str:
	return hashlib.sha256(value.encode()).hexdigest()


def _setting(company: str, field: str, default=1):
	value = frappe.db.get_value("Estate Settings", company, field)
	return default if value is None else value


def _staff():
	if not set(frappe.get_roles()) & set(STAFF) and frappe.session.user != "Administrator":
		frappe.throw(_("Only the estate office can do this."), frappe.PermissionError)


def _on(company: str):
	if not owners.enabled(company):
		frappe.throw(_("Rentals are not switched on for this estate."))


def validate(doc):
	"""The status changes only through the functions here."""
	if not doc.is_new() and doc.has_value_changed("status") and not doc.flags.via_action:
		frappe.throw(_("Use the buttons to move an application on; the status is not edited."))


def _save(doc):
	doc.flags.via_action = True
	doc.save(ignore_permissions=True)
	return doc


# -- invitation ---------------------------------------------------------------------------------------------------------------------------
def link(token: str) -> str:
	return f"{frappe.utils.get_url()}/rent-apply/{token}"


@frappe.whitelist()
def invite(unit: str, invitee_name: str, channel: str = "Email", email: str | None = None, phone: str | None = None, on_behalf: int = 0):
	"""Invite a prospective renter to register for a unit. Returns the application's name; the link goes to the renter, not back to the caller."""
	_staff()
	company, lettable = frappe.db.get_value("Unit", unit, ["company", "lettable"])
	_on(company)
	if not lettable:
		frappe.throw(_("{0} is not marked lettable.").format(unit))
	if channel != "Email":
		frappe.throw(_("Invitations go by e-mail for now: WhatsApp follows the rental message templates."))
	if not (invitee_name or "").strip() or not (email or "").strip():
		frappe.throw(_("Give the person's name and e-mail address."))
	token = secrets.token_urlsafe(32)
	doc = frappe.get_doc({"doctype": APP, "unit": unit, "company": company, "status": INVITED, "invitee_name": invitee_name.strip(), "invite_channel": channel,
		"invitee_email": email.strip(), "invitee_phone": phone, "invite_hash": _hash(token), "invite_expires": add_days(now_datetime(), INVITE_DAYS),
		"invited_by": frappe.session.user, "invited_on": now_datetime(), "entered_by_staff": int(bool(on_behalf))})
	doc.flags.via_action = True
	doc.insert(ignore_permissions=True)
	_mail(email.strip(), _("Your registration for {0}").format(frappe.db.get_value("Unit", unit, "unit_name") or unit),
		_("<p>Hello {0},</p><p>Please register to rent this unit. The link below is yours alone and works for {1} days: <a href=\"{2}\">{2}</a></p>"
		"<p>You will confirm a code sent to you, give your details, upload an ID and agree to how your information is used.</p>").format(
			frappe.utils.escape_html(invitee_name.strip()), INVITE_DAYS, link(token)))
	return doc.name


def _mail(to: str, subject: str, message: str):
	try:
		frappe.sendmail(recipients=[to], subject=subject, message=message)
	except Exception:
		frappe.log_error(title="Renter registration e-mail was not sent", message=subject)


def by_token(token: str | None, states=(INVITED,)):
	"""The application a link names, or a plain refusal that says nothing about which part was wrong."""
	rows = frappe.get_all(APP, filters={"invite_hash": _hash(token or "-")}, pluck="name") if token else []
	if not rows:
		frappe.throw(_(INVALID), frappe.PermissionError)
	doc = frappe.get_doc(APP, rows[0])
	if doc.status not in states or doc.invite_used or get_datetime(doc.invite_expires) < now_datetime():
		frappe.throw(_(INVALID), frappe.PermissionError)
	return doc


# -- the code -----------------------------------------------------------------------------------------------------------------------------
def deliver_code(doc, code: str):
	"""The seam for the phone channel. Today the code goes to the e-mail address the invitation went to."""
	_mail(doc.invitee_email, _("Your registration code"), _("<p>Your code is <b>{0}</b>. It works for {1} minutes. If you did not ask for it, ignore this message.</p>").format(code, CODE_MINUTES))


@frappe.whitelist(allow_guest=True)
def send_code(token: str):
	from estate_ops.whatsapp.ratelimit import check_rate_limit

	doc = by_token(token)
	if not check_rate_limit(f"renter-code:{doc.name}", limit=5, window_seconds=3600):
		frappe.throw(_("Too many codes asked for. Try again in an hour."))
	code = f"{secrets.randbelow(10**6):06d}"
	doc.otp_hash, doc.otp_expires, doc.otp_tries = _hash(doc.name + code), add_to_date(now_datetime(), minutes=CODE_MINUTES), 0
	_save(doc)
	deliver_code(doc, code)
	return {"sent": True}


@frappe.whitelist(allow_guest=True)
def verify_code(token: str, code: str):
	doc = by_token(token)
	if not doc.otp_hash or not doc.otp_expires or get_datetime(doc.otp_expires) < now_datetime():
		frappe.throw(_("That code has run out. Ask for a new one."))
	if int(doc.otp_tries or 0) >= CODE_TRIES:
		frappe.throw(_("Too many wrong codes. Ask for a new one."))
	if not secrets.compare_digest(doc.otp_hash, _hash(doc.name + re.sub(r"\D", "", code or ""))):
		doc.otp_tries = int(doc.otp_tries or 0) + 1
		_save(doc)
		frappe.db.commit()  # the count must survive the refusal below
		frappe.throw(_("That code is not right."))
	doc.phone_verified, doc.otp_hash, doc.otp_expires, doc.otp_tries = 1, None, None, 0  # single use
	_save(doc)
	return {"verified": True}


# -- submitting ---------------------------------------------------------------------------------------------------------------------------
def _consents_given(consents) -> set:
	return {c if isinstance(c, str) else c.get("kind") for c in (consents or [])}


@frappe.whitelist(allow_guest=True)
def submit(token: str, data, consents=None):
	data, consents = frappe.parse_json(data) or {}, frappe.parse_json(consents) or []
	doc = by_token(token)
	if not doc.phone_verified:
		frappe.throw(_("Confirm the code first."))
	for key, label in REQUIRED.items():
		if not str(data.get(key) or "").strip():
			frappe.throw(_("Please give {0}.").format(label))
	nin = re.sub(r"\s", "", str(data["nin"]))
	if not re.fullmatch(r"\d{11}", nin):
		frappe.throw(_("A NIN is 11 digits."))
	dob = getdate(data["date_of_birth"])
	if dob >= getdate(today()) or date_diff(today(), dob) < 18 * 365:
		frappe.throw(_("The renter must be an adult."))
	if data["id_type"] not in ID_TYPES:
		frappe.throw(_("Choose the kind of ID from the list."))
	if int(data.get("adults") or 0) < 1:
		frappe.throw(_("Say how many adults will live in the unit."))
	guarantor_named = any(str(data.get(k) or "").strip() for k in ("guarantor_name", "guarantor_phone", "guarantor_address", "guarantor_occupation"))
	if _setting(doc.company, "renter_guarantor_required") and not (data.get("guarantor_name") and data.get("guarantor_phone")):
		frappe.throw(_("A guarantor's name and phone are needed."))
	given = _consents_given(consents)
	for kind in (TENANCY, NIN_CONSENT):
		if kind not in given:
			frappe.throw(_("You need to agree to: {0}.").format(kind))
	if (guarantor_named or str(data.get("prev_landlord_name") or "").strip()) and CONTACT_CONSENT not in given:
		frappe.throw(_("You need to agree to: {0}.").format(CONTACT_CONSENT))
	files = {r.side for r in frappe.get_all(ID_FILE, filters={"application": doc.name}, fields=["side"])}
	if "Front" not in files:
		frappe.throw(_("Upload the front of your ID."))
	for key in FIELDS:
		if key in data and key != "full_name":
			doc.set(key, data[key])
	doc.full_name = data["full_name"].strip()
	doc.nin_last4 = nin[-4:]
	version, ip, now = str(_setting(doc.company, "privacy_notice_version", "1")), frappe.local.request_ip if getattr(frappe.local, "request_ip", None) else None, now_datetime()
	doc.set("consents", [])
	for kind in sorted(given & {TENANCY, NIN_CONSENT, CONTACT_CONSENT}):
		doc.append("consents", {"kind": kind, "notice_version": version, "given_on": now, "ip_address": ip})
	doc.status, doc.submitted_on, doc.invite_used = SUBMITTED, now, 1
	_save(doc)
	_keep_nin(doc.name, nin)
	run_check(doc.name)
	return {"submitted": True, "reference": doc.name}


def _keep_nin(name: str, nin: str):
	from frappe.utils.password import set_encrypted_password

	set_encrypted_password(APP, name, nin, "nin")


def _erase_nin(name: str):
	frappe.db.delete("__Auth", {"doctype": APP, "name": name, "fieldname": "nin"})


def run_check(name: str):
	"""Ask the provider. A result erases the NIN; a provider that is down leaves the check Pending (retried daily)."""
	from frappe.utils.password import get_decrypted_password

	doc = frappe.get_doc(APP, name)
	nin = get_decrypted_password(APP, name, "nin", raise_exception=False)
	if not nin:
		return doc
	try:
		result = verification.check(doc.company, nin, doc.full_name, doc.date_of_birth)
	except verification.ProviderDown:
		doc.nin_check_status = "Pending"
		return _save(doc)
	doc.update({"nin_check_status": result["status"], "nin_provider": result["provider"], "nin_reference": result["reference"], "nin_matched_name": result["matched_name"],
		"nin_checked_on": now_datetime()})
	_save(doc)
	_erase_nin(name)
	return doc


# -- ID images ----------------------------------------------------------------------------------------------------------------------------
@frappe.whitelist(allow_guest=True)
def add_id_file(token: str, side: str, filename: str, content: bytes):
	"""Attach one ID image (front, back or selfie) as a private file no estate role can open. Replaces an earlier upload of the same side."""
	doc = by_token(token)
	if not doc.phone_verified:
		frappe.throw(_("Confirm the code first."))
	if side not in SIDES:
		frappe.throw(_("Say which side this is."))
	content = content.encode("latin-1") if isinstance(content, str) else content
	if not content or len(content) > MAX_BYTES:
		frappe.throw(_("A file must be there and no bigger than 5 MB."))
	if not content.startswith(MAGIC):
		frappe.throw(_("Upload a photo (JPG or PNG) or a PDF."))
	for row in frappe.get_all(ID_FILE, filters={"application": doc.name, "side": side}, pluck="name"):
		frappe.flags.renter_application_purge = True
		try:
			_drop_file_record(row)
		finally:
			frappe.flags.renter_application_purge = False
	record = frappe.get_doc({"doctype": ID_FILE, "application": doc.name, "side": side, "uploaded_on": now_datetime()}).insert(ignore_permissions=True)
	stored = frappe.get_doc({"doctype": "File", "file_name": frappe.scrub(f"{doc.name}-{side}") + _ext(content), "content": content, "attached_to_doctype": ID_FILE,
		"attached_to_name": record.name, "is_private": 1}).insert(ignore_permissions=True)
	record.db_set("file", stored.file_url)
	return {"stored": side}


def _ext(content: bytes) -> str:
	return ".pdf" if content.startswith(b"%PDF") else ".png" if content.startswith(b"\x89PNG") else ".jpg"


def _drop_file_record(name: str):
	for f in frappe.get_all("File", filters={"attached_to_doctype": ID_FILE, "attached_to_name": name}, pluck="name"):
		frappe.delete_doc("File", f, ignore_permissions=True, force=True)
	frappe.delete_doc(ID_FILE, name, ignore_permissions=True, force=True)


@frappe.whitelist()
def view_id(application: str, side: str):
	"""Serve one ID image to the President or Administrator, and log the view. Nothing else can open it."""
	if not set(frappe.get_roles()) & set(ID_ROLES):
		frappe.throw(_("Only the Estate President and Administrator can see an ID document."), frappe.PermissionError)
	row = frappe.db.get_value(ID_FILE, {"application": application, "side": side}, ["name", "file"], as_dict=True)
	if not row or not row.file:
		frappe.throw(_("There is no {0} image.").format(side.lower()))
	file = frappe.get_doc("File", {"file_url": row.file, "attached_to_name": row.name})
	frappe.get_doc({"doctype": ID_VIEW, "application": application, "side": side, "viewed_by": frappe.session.user, "viewed_on": now_datetime()}).insert(ignore_permissions=True)
	frappe.local.response.filename = file.file_name
	frappe.local.response.filecontent = file.get_content()
	frappe.local.response.type = "download"


# -- review -------------------------------------------------------------------------------------------------------------------------------
@frappe.whitelist()
def start_review(name: str):
	_staff()
	doc = frappe.get_doc(APP, name)
	if doc.status != SUBMITTED:
		frappe.throw(_("Only a submitted application can be taken for review."))
	doc.status, doc.reviewer = REVIEW, frappe.session.user
	return _save(doc).name


@frappe.whitelist()
def decide(name: str, decision: str, reason: str = ""):
	"""Staff approve or reject. Approval needs a real NIN answer (never a pending one); a No match needs a reason. With the owner's agreement switched on, approval
	passes to the primary owner and the application stays Under review."""
	_staff()
	doc = frappe.get_doc(APP, name)
	if doc.status != REVIEW:
		frappe.throw(_("Take the application for review first."))
	reason = (reason or "").strip()
	if decision == "Reject":
		if not reason:
			frappe.throw(_("Give the reason."))
		return _finish(doc, REJECTED, reason)
	if decision != "Approve":
		frappe.throw(_("Choose Approve or Reject."))
	if doc.nin_check_status not in (verification.MATCH, verification.PARTIAL, verification.NO_MATCH):
		frappe.throw(_("The NIN check has not come back: an application is never approved before it does."))
	if doc.nin_check_status != verification.MATCH and not reason:
		frappe.throw(_("The NIN check was {0}: say why you are approving anyway.").format(doc.nin_check_status.lower()))
	doc.decision_reason = reason or doc.decision_reason
	if _setting(doc.company, "renter_owner_approval"):
		doc.owner_approval = "Awaiting"
		_save(doc)
		_tell_owner(doc)
		return doc.name
	return _finish(doc, APPROVED, reason)


def _finish(doc, status, reason):
	doc.status, doc.decision_reason, doc.decided_by, doc.decided_on = status, reason or doc.decision_reason, frappe.session.user, now_datetime()
	if status == APPROVED:
		_make_renter(doc)
	return _save(doc).name


def primary_owner(doc):
	building = frappe.db.get_value("Unit", doc.unit, "building")
	return next((o["owner"] for o in owners.owners_of(building, today()) if o["role"] == "primary"), None) if building else None


def _tell_owner(doc):
	owner = primary_owner(doc)
	to = owner and frappe.db.get_value("Customer", owner, "email_id")
	if not to:
		frappe.log_error(title="Renter application: the primary owner has no e-mail address", message=doc.name)
		return
	_mail(to, _("An applicant for {0} needs your agreement").format(frappe.db.get_value("Unit", doc.unit, "unit_name") or doc.unit),
		_("<p>The estate office has reviewed an application to rent {0}: {1}. Please approve or reject the applicant in your owner portal.</p>").format(
			frappe.utils.escape_html(frappe.db.get_value("Unit", doc.unit, "unit_name") or doc.unit), frappe.utils.escape_html(doc.full_name)))


@frappe.whitelist()
def owner_decide(name: str, decision: str, reason: str = ""):
	"""The primary owner (and nobody else) agrees or does not."""
	doc = frappe.get_doc(APP, name)
	if doc.owner_approval != "Awaiting" or doc.status != REVIEW:
		frappe.throw(_("This application is not waiting for the owner."))
	from estate_ops.portal import landlord, self_dealing

	owner = primary_owner(doc)
	mine = set()
	for contact in landlord.contacts_of_user(frappe.session.user):
		mine |= self_dealing.customers_of_contact(contact)
	if not owner or owner not in mine:
		frappe.throw(_("Only the primary owner of this property can decide."), frappe.PermissionError)
	reason = (reason or "").strip()
	if decision == "Reject" and not reason:
		frappe.throw(_("Give the reason."))
	if decision not in ("Approve", "Reject"):
		frappe.throw(_("Choose Approve or Reject."))
	doc.owner_approval = "Approved" if decision == "Approve" else "Rejected"
	doc.owner_decided_by, doc.owner_decided_on = frappe.session.user, now_datetime()
	if decision == "Reject":
		return _finish(doc, REJECTED, _("The owner did not agree: {0}").format(reason))
	return _finish(doc, APPROVED, doc.decision_reason)


def _make_renter(doc):
	"""The renter, ready for a lease: a Customer and a Contact carrying the e-mail and phone from the registration."""
	customer = frappe.get_doc({"doctype": "Customer", "customer_name": doc.full_name, "customer_type": "Individual"}).insert(ignore_permissions=True)
	first, _sp, last = doc.full_name.strip().partition(" ")
	existing = frappe.db.get_value("Contact Phone", {"phone": doc.phone, "parenttype": "Contact"}, "parent")  # Frappe allows one active Contact per phone number
	if existing:
		contact = frappe.get_doc("Contact", existing)
		contact.append("links", {"link_doctype": "Customer", "link_name": customer.name})
		contact.save(ignore_permissions=True)
	else:
		contact = frappe.get_doc({"doctype": "Contact", "first_name": first, "last_name": last, "email_ids": [{"email_id": doc.email, "is_primary": 1}],
			"phone_nos": [{"phone": doc.phone, "is_primary_mobile_no": 1}], "links": [{"link_doctype": "Customer", "link_name": customer.name}]}).insert(ignore_permissions=True)
	doc.renter_customer, doc.renter_contact = customer.name, contact.name


# -- the daily job ------------------------------------------------------------------------------------------------------------------------
def daily():
	"""Retry pending NIN checks; expire invitations; delete rejected applications 90 days after the decision. Scheduled work goes on whatever the licence."""
	for name in frappe.get_all(APP, filters={"nin_check_status": "Pending", "status": ["in", (SUBMITTED, REVIEW)]}, pluck="name"):
		try:
			run_check(name)
		except Exception:
			frappe.log_error(title="Renter application: the NIN retry failed", message=name)
	for name in frappe.get_all(APP, filters={"status": INVITED, "invite_expires": ["<", now_datetime()]}, pluck="name"):
		doc = frappe.get_doc(APP, name)
		doc.status = EXPIRED
		_save(doc)
	cutoff = add_days(today(), -REJECTED_KEEP_DAYS)
	for name in frappe.get_all(APP, filters={"status": REJECTED, "decided_on": ["<", cutoff]}, pluck="name"):
		purge(name)
	for name in id_images_due():
		try:
			delete_id_images(name)
		except Exception:
			frappe.log_error(title="Renter application: ID image retention failed", message=name)


ID_KEEP_DAYS = 365  # approved renters' ID images are deleted 12 months after the lease ends (spec 17.4)
ENDED_LEASES = ("Expired", "Ended", "Renewed")


def id_images_due(today_=None) -> list:
	"""Approved applications whose ID images are due for deletion: the renter's leases have all ended (Expired, Ended or Renewed onward) and the last end date was more
	than 12 months ago, no lease of theirs has a dispute open; or no lease was ever made and 12 months passed since approval (the purpose is gone). The NIN result stays."""
	day = getdate(today_ or today())
	due = []
	for name, customer, decided in frappe.db.sql(
			"""select a.name, a.renter_customer, a.decided_on from `tabRenter Application` a where a.status = %s and ifnull(a.id_images_deleted_on, '') = ''
			and exists (select 1 from `tabRenter ID File` f where f.application = a.name)""", (APPROVED,)):
		leases = frappe.db.sql(
			"""select l.status, l.end_date, l.dispute_open from `tabLease` l join `tabLease Renter` r on r.parent = l.name where r.customer = %s""", (customer,)) if customer else []
		if leases:
			if any(status not in ENDED_LEASES or dispute for status, _end, dispute in leases):
				continue
			if date_diff(day, max(getdate(end) for _s, end, _d in leases)) <= ID_KEEP_DAYS:
				continue
		elif not decided or date_diff(day, getdate(decided)) <= ID_KEEP_DAYS:
			continue
		due.append(name)
	return due


def delete_id_images(name: str):
	"""Delete the ID image files and their records; the application and the NIN result stay. Logged as a comment on the application."""
	frappe.flags.renter_application_purge = True
	try:
		for row in frappe.get_all(ID_FILE, filters={"application": name}, pluck="name"):
			_drop_file_record(row)
	finally:
		frappe.flags.renter_application_purge = False
	frappe.db.set_value(APP, name, "id_images_deleted_on", today())
	frappe.get_doc({"doctype": "Comment", "comment_type": "Info", "reference_doctype": APP, "reference_name": name,
	                "content": "ID images deleted by the retention rule (12 months after the last lease ended)."}).insert(ignore_permissions=True)


def purge(name: str):
	frappe.flags.renter_application_purge = True
	try:
		for row in frappe.get_all(ID_FILE, filters={"application": name}, pluck="name"):
			_drop_file_record(row)
		for log in frappe.get_all(ID_VIEW, filters={"application": name}, pluck="name"):
			frappe.delete_doc(ID_VIEW, log, ignore_permissions=True, force=True)
		_erase_nin(name)
		frappe.delete_doc(APP, name, ignore_permissions=True, force=True)
	finally:
		frappe.flags.renter_application_purge = False
