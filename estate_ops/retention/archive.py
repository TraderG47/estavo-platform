"""Archive-then-purge of a Former Resident (spec section 6). System Manager only.

Two steps, in this order, and step 2 only runs if step 1 verified:

1. EXPORT FIRST: every record of the person is written as JSON, encrypted with
   age to the backup recipient (public key only; this code can never decrypt),
   uploaded to R2 under ``archive/former-residents/<year>/`` and VERIFIED
   (size + SHA-256 of what R2 returns).
2. THEN FLUSH, in one transaction: personal data is anonymised everywhere (name
   "Former Resident #ID"; phone, email, address, message content cleared),
   access codes / message logs / the portal user are deleted, and submitted
   invoices, payments and GL entries are anonymised but NEVER deleted, so the
   books still balance.

The same action serves an early purge (before the retention period): `preview`
shows what will be exported and anonymised, and `archive_purge` needs the preview's
token plus a typed confirmation.
"""

import hashlib
import json

import frappe
from frappe import _
from frappe.model.naming import make_autoname
from frappe.utils import now_datetime, nowdate

PURGE_ROLES = {"Estate Administrator", "System Manager"}
KEY_PREFIX = "archive/former-residents"


# -- what belongs to the person ---------------------------------------------------


def _own_customer(contact: str):
	"""The Customer this person's records hang off, if it is theirs alone: i.e. no
	*other* current Resident shares it (a Household member's Customer is the
	Primary Resident's account and must not be touched)."""
	customers = frappe.get_all("Unit Occupant", filters={"contact": contact, "parenttype": "Unit"}, pluck="customer")
	for customer in dict.fromkeys(customers):
		shared = frappe.db.sql(
			"""select 1 from `tabUnit Occupant` uo join `tabContact` c on c.name = uo.contact
			where uo.parenttype = 'Unit' and uo.customer = %s and uo.contact != %s
				and (uo.active_to is null or uo.active_to >= curdate())
				and ifnull(c.estate_resident_status, '') != 'Former Resident' limit 1""",
			(customer, contact),
		)
		if not shared:
			return customer
	return None


def scope(contact: str) -> dict:
	"""Names of every record that belongs to this person."""
	customer = _own_customer(contact)
	user = frappe.db.get_value("Contact", contact, "user")
	phone_numbers = frappe.get_all("Contact Phone", filters={"parent": contact}, pluck="phone")
	return {
		"contact": contact,
		"user": user,
		"customer": customer,
		"occupancies": frappe.get_all("Unit Occupant", filters={"contact": contact, "parenttype": "Unit"}, pluck="name"),
		"access_codes": frappe.get_all("Access Code", filters={"requested_by": contact}, pluck="name"),
		"message_logs": frappe.get_all("WhatsApp Message Log", filters={"contact": contact}, pluck="name"),
		"issues": frappe.get_all("Issue", filters={"contact": contact}, pluck="name"),
		"invoices": frappe.get_all("Sales Invoice", filters={"customer": customer}, pluck="name") if customer else [],
		"payments": frappe.get_all("Payment Entry", filters={"party_type": "Customer", "party": customer}, pluck="name") if customer else [],
		"gl_entries": frappe.get_all("GL Entry", filters={"party_type": "Customer", "party": customer}, pluck="name") if customer else [],
		# move-outs of this person, or listing them as a household member (and any billed to their own account)
		"move_out_requests": sorted(set(
			frappe.get_all("Move Out Request", filters={"contact": contact}, pluck="name")
			+ frappe.get_all("Move Out Person", filters={"contact": contact, "parenttype": "Move Out Request"}, pluck="parent")
			+ (frappe.get_all("Move Out Request", filters={"customer": customer}, pluck="name") if customer else [])
		)),
		"phone_numbers": phone_numbers,
	}


def counts(sc: dict) -> dict:
	return {k: (len(v) if isinstance(v, list) else (1 if v else 0)) for k, v in sc.items() if k not in ("contact", "phone_numbers")}


def _token(contact: str, sc: dict) -> str:
	return hashlib.sha256(json.dumps([contact, counts(sc), frappe.session.user]).encode()).hexdigest()[:16]


def _require_purge_role():
	if not PURGE_ROLES & set(frappe.get_roles()):
		frappe.throw(_("Archive / purge is an Estate Administrator action."), frappe.PermissionError)


def _require_former(contact: str):
	if frappe.db.get_value("Contact", contact, "estate_resident_status") != "Former Resident":
		frappe.throw(_("Only a Former Resident can be archived: move them out first."))
	if frappe.db.get_value("Contact", contact, "estate_anonymised"):
		frappe.throw(_("This person has already been anonymised."))


@frappe.whitelist()
def preview(contact: str) -> dict:
	"""What will be exported (everything below) and anonymised, plus the token the
	purge requires. Shown to the System Manager before anything happens."""
	_require_purge_role()
	_require_former(contact)
	sc = scope(contact)
	return {
		"contact": contact,
		"will_export_and_anonymise": counts(sc),
		"will_delete": {k: len(sc[k]) for k in ("access_codes", "message_logs")} | {"portal_user": 1 if sc["user"] else 0},
		"will_anonymise_but_keep": {k: len(sc[k]) for k in ("invoices", "payments", "gl_entries", "issues", "move_out_requests")},
		"customer_shared_with_current_residents": sc["customer"] is None,
		"confirm_with": f"PURGE {contact}",
		"token": _token(contact, sc),
	}


# -- step 1: export -----------------------------------------------------------------


def export_records(sc: dict) -> bytes:
	def docs(doctype, names):
		out = []
		for n in names:
			d = frappe.get_doc(doctype, n).as_dict()
			out.append(d)
		return out

	payload = {
		"exported_on": str(now_datetime()),
		"exported_by": frappe.session.user,
		"contact": docs("Contact", [sc["contact"]]),
		"customer": docs("Customer", [sc["customer"]]) if sc["customer"] else [],
		"user": ([{k: v for k, v in frappe.get_doc("User", sc["user"]).as_dict().items() if k not in ("new_password", "api_secret")}] if sc["user"] else []),
		"unit_occupancies": [frappe.db.get_value("Unit Occupant", n, "*", as_dict=True) for n in sc["occupancies"]],
		"access_codes": docs("Access Code", sc["access_codes"]),
		"whatsapp_message_logs": docs("WhatsApp Message Log", sc["message_logs"]),
		"issues": docs("Issue", sc["issues"]),
		"move_out_requests": docs("Move Out Request", sc["move_out_requests"]),
		"sales_invoices": docs("Sales Invoice", sc["invoices"]),
		"payment_entries": docs("Payment Entry", sc["payments"]),
		"gl_entries": [frappe.db.get_value("GL Entry", n, "*", as_dict=True) for n in sc["gl_entries"]],
	}
	return json.dumps(payload, default=str, indent=1).encode()


def _config() -> dict:
	cfg = frappe.conf.get("estate_archive")
	if not cfg or not all(cfg.get(k) for k in ("endpoint", "access_key_id", "secret_access_key", "bucket", "age_recipient")):
		frappe.throw(_("Archive storage isn't configured (site_config estate_archive: endpoint, access_key_id, secret_access_key, bucket, age_recipient)."))
	return cfg


def encrypt(data: bytes, recipient: str) -> bytes:
	"""age-encrypt to a public recipient. The matching private key never exists on
	this server, so this code cannot read the export back."""
	import pyrage

	return pyrage.encrypt(data, [pyrage.x25519.Recipient.from_str(recipient)])


def upload_and_verify(key: str, ciphertext: bytes) -> dict:
	"""Upload to R2 and read it back: size and SHA-256 must match."""
	import boto3

	cfg = _config()
	s3 = boto3.client(
		"s3",
		endpoint_url=cfg["endpoint"],
		aws_access_key_id=cfg["access_key_id"],
		aws_secret_access_key=cfg["secret_access_key"],
		region_name="auto",
	)
	s3.put_object(Bucket=cfg["bucket"], Key=key, Body=ciphertext)
	head = s3.head_object(Bucket=cfg["bucket"], Key=key)
	stored = s3.get_object(Bucket=cfg["bucket"], Key=key)["Body"].read()
	want = hashlib.sha256(ciphertext).hexdigest()
	if head["ContentLength"] != len(ciphertext) or hashlib.sha256(stored).hexdigest() != want:
		frappe.throw(_("The archive upload could not be verified; nothing was purged."))
	return {"key": key, "bytes": len(ciphertext), "sha256": want}


def _log(archive_id, action, contact_counts, **extra):
	frappe.get_doc(
		{
			"doctype": "Resident Archive Log",
			"archive_id": archive_id,
			"action": action,
			"performed_by": frappe.session.user,
			"performed_on": now_datetime(),
			"counts": json.dumps(contact_counts),
			**extra,
		}
	).insert(ignore_permissions=True)


# -- the action -----------------------------------------------------------------------


@frappe.whitelist()
def archive_purge(contact: str, confirm: str, token: str) -> dict:
	_require_purge_role()
	_require_former(contact)
	if confirm != f"PURGE {contact}":
		frappe.throw(_("Typed confirmation does not match."))
	sc = scope(contact)
	if token != _token(contact, sc):
		frappe.throw(_("Run the preview first (or the records changed since you did): nothing was purged."))

	archive_id = make_autoname("FRID-.#####")
	label = f"Former Resident #{archive_id.split('-')[1]}"

	# Step 1: export first, and verify it.
	cfg = _config()
	ciphertext = encrypt(export_records(sc), cfg["age_recipient"])
	key = f"{KEY_PREFIX}/{nowdate()[:4]}/{archive_id}.json.age"
	uploaded = upload_and_verify(key, ciphertext)
	_log(archive_id, "Export", counts(sc), export_key=uploaded["key"], export_sha256=uploaded["sha256"], export_bytes=uploaded["bytes"])
	frappe.db.commit()  # the export record survives even if the flush fails

	# Step 2: flush, all-or-nothing.
	try:
		flush(sc, label)
		_log(archive_id, "Purge", counts(sc), export_key=uploaded["key"], export_sha256=uploaded["sha256"], export_bytes=uploaded["bytes"])
		frappe.db.commit()
	except Exception:
		frappe.db.rollback()
		raise
	return {"archive_id": archive_id, "label": label, "export": uploaded}


def flush(sc: dict, label: str):
	"""Anonymise and delete. Frappe's own doc validation is bypassed on purpose
	(submitted documents can't be edited), so this writes with SQL: only text
	columns of the person's own records; amounts and links stay."""
	contact, customer, user = sc["contact"], sc["customer"], sc["user"]

	for name in sc["access_codes"]:
		frappe.delete_doc("Access Code", name, force=1, ignore_permissions=True)
	for name in sc["message_logs"]:
		frappe.delete_doc("WhatsApp Message Log", name, force=1, ignore_permissions=True)

	_anonymise_move_outs(sc["move_out_requests"], contact, label)  # before the Contact is renamed

	# Contact: personal data cleared, then renamed so the old name is gone from every link.
	frappe.db.delete("Contact Phone", {"parent": contact})
	frappe.db.delete("Contact Email", {"parent": contact})
	frappe.db.set_value(
		"Contact",
		contact,
		{
			"first_name": "Former Resident", "middle_name": None, "last_name": label.split(" ")[-1],
			"salutation": None, "gender": None, "company_name": None, "designation": None,
			"address": None, "mobile_no": None, "phone": None, "email_id": None, "user": None,
			"estate_anonymised": 1, "estate_retention_review_due": 0,
		},
		update_modified=False,
	)
	if user:
		frappe.delete_doc("User", user, force=1, ignore_permissions=True)

	if customer:
		_anonymise_customer(customer, label)
	_anonymise_issues(sc["issues"], label)
	_clear_addresses(contact, customer, label)

	new_contact = frappe.rename_doc("Contact", contact, label, force=True)
	frappe.db.set_value("Contact", new_contact, "full_name", label, update_modified=False)
	return new_contact


def _set_if_columns(table: str, where_field: str, where_value: str, values: dict):
	"""UPDATE only the columns that exist on this table (versions differ)."""
	cols = {k: v for k, v in values.items() if frappe.db.has_column(table.removeprefix("tab"), k)}
	if cols:
		assignments = ", ".join(f"`{k}` = %({k})s" for k in cols)
		frappe.db.sql(f"update `{table}` set {assignments} where `{where_field}` = %(_w)s", {**cols, "_w": where_value})


def _anonymise_customer(customer: str, label: str):
	blank = {k: None for k in ("primary_address", "customer_primary_address", "customer_primary_contact", "mobile_no", "email_id", "image", "website", "tax_id", "customer_details", "estate_status_reason", "virtual_account_number", "virtual_account_bank", "virtual_account_name")}
	_set_if_columns("tabCustomer", "name", customer, {**blank, "customer_name": label, "disabled": 1})
	# Submitted documents: text copies of name/address/contact only. Never deleted, amounts untouched.
	text_blank = {k: None for k in ("address_display", "customer_address", "shipping_address", "shipping_address_name", "contact_display", "contact_mobile", "contact_email", "contact_person", "company_address_display", "po_no", "remarks")}
	_set_if_columns("tabSales Invoice", "customer", customer, {**text_blank, "customer_name": label, "title": label})
	_set_if_columns("tabPayment Entry", "party", customer, {"party_name": label, "title": label, "remarks": None, "reference_no": None})
	_set_if_columns("tabGL Entry", "party", customer, {"remarks": None})
	frappe.rename_doc("Customer", customer, label, force=True)


def _anonymise_move_outs(names, contact, label):
	"""The person's name and phone on the request and its household list; the exit form PDF (names and phones) and the
	request's version history are deleted."""
	for name in names:
		if frappe.db.get_value("Move Out Request", name, "contact") == contact:
			frappe.db.set_value("Move Out Request", name, "person_name", label, update_modified=False)
		frappe.db.sql(
			"""update `tabMove Out Person` set person_name = %s, phone = null
			where parenttype = 'Move Out Request' and parent = %s and contact = %s""",
			(label, name, contact),
		)
		for file in frappe.get_all("File", filters={"attached_to_doctype": "Move Out Request", "attached_to_name": name}, pluck="name"):
			frappe.delete_doc("File", file, force=1, ignore_permissions=True)
		frappe.db.set_value("Move Out Request", name, "exit_form", None, update_modified=False)
		frappe.db.delete("Version", {"ref_doctype": "Move Out Request", "docname": name})


def _anonymise_issues(names, label):
	for name in names:
		_set_if_columns("tabIssue", "name", name, {"subject": f"{label}: issue", "description": None, "raised_by": None, "customer_name": label})


def _clear_addresses(contact, customer, label):
	linked = set()
	for parent_doctype, parent in (("Contact", contact), ("Customer", customer)):
		if parent:
			linked |= set(frappe.get_all("Dynamic Link", filters={"link_doctype": parent_doctype, "link_name": parent, "parenttype": "Address"}, pluck="parent"))
	for name in linked:
		_set_if_columns("tabAddress", "name", name, {"address_title": label, "address_line1": "(removed)", "address_line2": None, "city": "(removed)", "state": None, "pincode": None, "email_id": None, "phone": None, "fax": None})
