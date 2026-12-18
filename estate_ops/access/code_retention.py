"""Access-code retention (spec addendum): codes that are used, expired or cancelled for longer than the estate's
`access_code_retention_days` (default 365) are exported (with their uses) to an encrypted CSV in R2, read back, and only then
deleted. A small batch each night; a failed upload deletes nothing. Active codes are never touched."""

import frappe

from estate_ops import services
from frappe.utils import add_days, cint, now_datetime

from estate_ops.access.guard_admin import _csv_gz
from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting

BATCH = 200
CODE_FIELDS = ["name", "code", "status", "code_type", "unit", "company", "visitor", "requested_by", "issued_by", "valid_from", "valid_to",
	"max_uses", "uses_count", "cancel_reason", "cancelled_by", "cancelled_on", "creation"]


def use_fields() -> list:
	return ["name", "parent", "idx", "creation"] + [f.fieldname for f in frappe.get_meta("Access Code Use").fields if f.fieldtype not in ("Section Break", "Column Break", "Table")]


def due_codes(company: str, limit: int | None = None) -> list:
	days = max(90, cint(get_setting(company, "access_code_retention_days")))
	cutoff = add_days(now_datetime(), -days)
	return frappe.get_all(
		"Access Code", filters={"company": company, "status": ["!=", "Active"], "valid_to": ["<", cutoff]}, pluck="name", order_by="valid_to", limit=limit or BATCH
	)


@services.job("access_codes")
def purge():
	"""Nightly (hooks.py)."""
	from estate_ops.retention import archive

	for company in frappe.get_all("Estate Settings", pluck="name"):
		names = due_codes(company)
		if not names:
			continue
		codes = frappe.get_all("Access Code", filters={"name": ["in", names]}, fields=CODE_FIELDS)
		uses = frappe.get_all("Access Code Use", filters={"parent": ["in", names], "parenttype": "Access Code"}, fields=use_fields())
		cfg = archive._config()
		stamp = f"{now_datetime():%Y/%m/%Y%m%d-%H%M%S}-{frappe.generate_hash(length=6)}"
		archive.upload_and_verify(f"access-codes/codes/{stamp}.csv.gz.age", archive.encrypt(_csv_gz(codes, CODE_FIELDS), cfg["age_recipient"]))
		archive.upload_and_verify(f"access-codes/uses/{stamp}.csv.gz.age", archive.encrypt(_csv_gz(uses, use_fields()), cfg["age_recipient"]))
		frappe.db.delete("Access Code Use", {"parent": ["in", names], "parenttype": "Access Code"})
		frappe.db.delete("Access Code", {"name": ["in", names]})
		frappe.db.commit()
