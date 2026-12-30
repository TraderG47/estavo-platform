"""Rent module R2b-2: the pages around renter registration.

* `/rent-apply/<token>`: the renter's own page. One page, three states (confirm the code, give details and upload the ID, done), driven by the application. No session: the
  token opens this one application and nothing else (rent spec 17.3). Every form posts to `act`, which does the work in `applications` and goes back to the page.
* `/my-estate/applications`: the primary owner's screen for applicants waiting for their agreement (rent spec 17.8, decision 2)."""
import frappe
from frappe import _

from estate_ops.rentals import applications as apps
from estate_ops.utils import system_user

DETAIL_FIELDS = tuple(f for f in apps.FIELDS) + ("nin",)
SIDE_FIELDS = {"id_front": "Front", "id_back": "Back", "id_selfie": "Selfie"}
CONSENT_FIELDS = {"consent_tenancy": apps.TENANCY, "consent_nin": apps.NIN_CONSENT, "consent_contact": apps.CONTACT_CONSENT}
PRIVACY_POINTS = (
	("Who is responsible for your information", "The estate or landlord you are applying to rent from is the data controller. Flexsource, which runs ESTAVO, handles it for them as their processor."),
	("Why we ask", "To decide whether to let you the unit, and to manage the tenancy if you are accepted."),
	("What we collect", "Only what this form asks for: your name, date of birth, contact details, NIN (we keep only its last four digits once it is checked), address history, work, next of kin, a guarantor, and a picture of an ID."),
	("Who sees it", "The estate office. Your ID images are seen only by the Estate President and Administrator, and every view is recorded. Your NIN and name go to the NIN checking service, and nobody else. Nothing is sent by WhatsApp."),
	("How long we keep it", "If you are not accepted, everything is deleted 90 days after the decision. If you are accepted, your ID images are deleted 12 months after your tenancy ends, unless a dispute is open. The result of the NIN check is kept with the tenancy record."),
	("Your rights", "You may ask to see, correct or delete your information, or to withdraw a consent, by writing to the estate office. You may complain to the Nigeria Data Protection Commission."),
)


def state(token: str) -> dict:
	"""What the page shows: {"ok": False} for a link that is wrong, expired or spent; otherwise the stage and the few facts the renter needs."""
	try:
		doc = apps.by_token(token, states=(apps.INVITED,))
	except frappe.PermissionError:
		done = frappe.db.get_value(apps.APP, {"invite_hash": apps._hash(token or "-")}, ["name", "status", "full_name"], as_dict=True)
		return {"ok": True, "stage": "done", "name": done.full_name, "reference": done.name} if done and done.status != apps.INVITED else {"ok": False}
	unit = frappe.db.get_value("Unit", doc.unit, ["unit_name", "building"], as_dict=True)
	sides = {r.side for r in frappe.get_all(apps.ID_FILE, filters={"application": doc.name}, fields=["side"])}
	return {"ok": True, "stage": "details" if doc.phone_verified else "code", "unit": unit.unit_name, "invitee": doc.invitee_name, "email": doc.invitee_email, "uploaded": sorted(sides),
		"guarantor_required": bool(apps._setting(doc.company, "renter_guarantor_required")), "id_types": apps.ID_TYPES, "privacy": PRIVACY_POINTS,
		"notice_version": str(apps._setting(doc.company, "privacy_notice_version", "1")), "controller": frappe.db.get_value("Estate Settings", doc.company, "estate_display_name") or doc.company}


def _flash(token: str, text: str):
	frappe.cache.set_value(f"rent_apply_flash:{apps._hash(token)[:16]}", text, expires_in_sec=120)


def take_flash(token: str):
	key = f"rent_apply_flash:{apps._hash(token or '-')[:16]}"
	text = frappe.cache.get_value(key)
	if text:
		frappe.cache.delete_value(key)
	return text


@frappe.whitelist(allow_guest=True)
def act(token, action=None):
	"""The forms on /rent-apply/<token>. Whatever is wrong comes back as a plain line on the page."""
	with system_user.acting_as(system_user.LINK):
		try:
			form = frappe.form_dict
			if action == "send_code":
				apps.send_code(token)
				_flash(token, _("We have sent a code to your e-mail address."))
			elif action == "verify":
				apps.verify_code(token, form.get("code"))
			elif action == "submit":
				for field, side in SIDE_FIELDS.items():
					for upload in (frappe.request.files.getlist(field) if frappe.request else []):
						if upload and upload.filename:
							apps.add_id_file(token, side, upload.filename, upload.read())
				apps.submit(token, {k: form.get(k) for k in DETAIL_FIELDS}, [kind for field, kind in CONSENT_FIELDS.items() if form.get(field)])
			else:
				frappe.throw(_("That is not something this page does."))
		except (frappe.ValidationError, frappe.PermissionError) as e:
			_flash(token, frappe.utils.strip_html(str(e)))
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = f"/rent-apply/{token}"


# -- the primary owner's screen ----------------------------------------------------------------------------------------------------------
def waiting_for(user: str | None = None) -> list:
	"""Applications waiting for this user's agreement as primary owner of the property. Staff and the renter's details beyond what the owner needs are not shown."""
	from estate_ops.portal import landlord, self_dealing

	user = user or frappe.session.user
	mine = set()
	for contact in landlord.contacts_of_user(user):
		mine |= self_dealing.customers_of_contact(contact)
	if not mine:
		return []
	rows = []
	for row in frappe.get_all(apps.APP, filters={"owner_approval": "Awaiting", "status": apps.REVIEW},
			fields=["name", "unit", "full_name", "occupation", "employer", "adults", "children", "nin_check_status", "guarantor_name", "decision_reason", "submitted_on"]):
		doc = frappe._dict(row, unit=row.unit)
		if apps.primary_owner(doc) in mine:
			rows.append(dict(row, unit_name=frappe.db.get_value("Unit", row.unit, "unit_name") or row.unit))
	return rows


@frappe.whitelist()
def owner_exit_act(name, decision=None, reason=None):
	"""The primary owner's decision on issuing a certificate of exit with a balance (rental businesses)."""
	from estate_ops.rentals import exits

	try:
		exits.owner_decide(name, decision, reason or "")
	except (frappe.ValidationError, frappe.PermissionError) as e:
		frappe.cache.set_value(f"rent_owner_flash:{frappe.session.user}", frappe.utils.strip_html(str(e)), expires_in_sec=60)
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = "/my-estate/applications"


@frappe.whitelist()
def owner_act(name, decision=None, reason=None):
	try:
		apps.owner_decide(name, decision, reason or "")
	except (frappe.ValidationError, frappe.PermissionError) as e:
		frappe.cache.set_value(f"rent_owner_flash:{frappe.session.user}", frappe.utils.strip_html(str(e)), expires_in_sec=60)
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = "/my-estate/applications"
