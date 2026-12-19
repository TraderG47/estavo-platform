"""Masking a COPY of live data before it is used with a network (docs/migrate.md in estate-erp).

Every phone number and email address, in every text column of the database, is replaced by a dummy value:
the same original always becomes the same dummy, so links between records (a User's name is their email)
still hold. The copy is then marked as masked. It never runs on the live site.

    bench --site <copy> execute estate_ops.utils.mask.run --kwargs "{'confirm': '<copy>'}"

A copy whose name does not end in .local must first be declared one: bench --site <copy> set-config -p estate_copy 1
"""

import hashlib
import re

import frappe

from estate_ops.payments import service_user
from estate_ops.utils import system_user

PRODUCTION = "portal.kingsbayestate.com.ng"
MARK = "estate_data_masked"
KEEP_DOMAINS = ("masked.invalid", "residents.example", "residents.invalid", "example.com", "example.org", "example.net")
# The system's own service accounts, which the code looks up by address. They are not people.
KEEP_ADDRESSES = (service_user.USER, system_user.WHATSAPP, system_user.LINK)

_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<![0-9A-Za-z])(\+?234[\s\-]?|0)([789][01]\d[\s\-]?\d{3}[\s\-]?\d{4})(?![0-9A-Za-z])")  # a Nigerian mobile, in running text
_PHONE_COLUMN = re.compile(r"^(mobile|mobile_no|phone|phone_no|phone_number|contact_mobile|contact_phone|whatsapp|whatsapp_no|whatsapp_number|recipient_id|verification_denied_number|whatsapp_messaged_number|whatsapp_optin_number)$")
_ONLY_NUMBER = re.compile(r"^\+?[\d\s()\-]{7,}$")


# Derived data, emptied instead of rewritten (it has no index to update by): `bench rebuild-global-search`.
EMPTIED = ("__global_search",)


class Masker:
	def email(self, match) -> str:
		address = match.group(0)
		if address.lower() in KEEP_ADDRESSES or address.rsplit("@", 1)[1].lower().endswith(KEEP_DOMAINS):
			return address
		return f"u{hashlib.sha256(address.lower().encode()).hexdigest()[:14]}@masked.invalid"

	def number(self, digits: str) -> str:
		"""The dummy last-10-digits for this number: "0" and nine digits from a hash of it. No Nigerian mobile
		starts so, and the same number gets the same dummy in every run, so an interrupted run can be repeated."""
		key = digits[-10:]
		if key.startswith("0"):
			return key  # already masked
		return f"0{int(hashlib.sha256(key.encode()).hexdigest(), 16) % 10**9:09d}"

	def in_text(self, match) -> str:
		prefix = match.group(1).rstrip(" -")
		return prefix + self.number(re.sub(r"\D", "", match.group(2)))

	def value(self, column: str, value: str) -> str:
		if _PHONE_COLUMN.match(column) and _ONLY_NUMBER.match(value.strip()):
			digits = re.sub(r"\D", "", value)
			if len(digits) <= 10:
				new = self.number(digits)
				return f"0{new}" if len(digits) == 11 else new
			head = digits[:-10]
			return ("+" if value.strip().startswith("+") else "") + head + self.number(digits)
		return _PHONE.sub(self.in_text, _EMAIL.sub(self.email, value))


def _guard(confirm):
	site = frappe.local.site
	if confirm != site:
		frappe.throw(f"Pass confirm='{site}' to mask this site.")
	if site == PRODUCTION and not frappe.conf.get("estate_copy"):
		frappe.throw("This has the live site's name. On a COPY only: set-config -p estate_copy 1 first.")
	if not (site.endswith(".local") or frappe.conf.get("estate_copy")):
		frappe.throw("Not marked as a copy (estate_copy). Nothing was changed.")


def text_columns(tables=None) -> list:
	rows = frappe.db.sql(
		"""select c.table_name, c.column_name from information_schema.columns c
		join information_schema.tables t on t.table_schema = c.table_schema and t.table_name = c.table_name and t.table_type = 'BASE TABLE'
		where c.table_schema = database() and c.data_type in ('char', 'varchar', 'tinytext', 'text', 'mediumtext', 'longtext', 'json')""")
	return sorted((t, c) for t, c in rows if not tables or t in tables)


def mask(tables=None, commit=True) -> dict:
	"""Rewrite every text column (or those of `tables`). Returns {(table, column): values changed}."""
	masker, changed = Masker(), {}
	has_name = set(frappe.db.sql_list("select table_name from information_schema.columns where table_schema = database() and column_name = 'name'"))
	for table in EMPTIED:
		if not tables or table in tables:
			frappe.db.sql(f"delete from `{table}`")
			if commit:
				frappe.db.commit()
	for table, column in text_columns(tables):
		if table in EMPTIED:
			continue
		if table == "__Auth" and column == "password":
			continue  # hashes and encrypted secrets
		key = "`name`" if table in has_name else f"`{column}`"
		rows = frappe.db.sql(f"select {key}, `{column}` from `{table}` where `{column}` like '%%@%%' or `{column}` regexp '[0-9][0-9 -]{{6,}}'")
		done = 0
		for ident, value in rows:
			if table == "tabEmail Queue" and column == "message":  # quoted-printable splits addresses: replace it whole
				new = "Subject: masked\n\nmasked"
			else:
				new = masker.value(column, value)
			if new == value:
				continue
			frappe.db.sql(f"update `{table}` set `{column}` = %s where {key} = %s", (new, ident))
			done += 1
			if commit and done % 2000 == 0:
				frappe.db.commit()
		if done:
			changed[(table, column)] = done
			if commit:
				print(f"{table}.{column}: {done}", flush=True)  # progress on a big copy
		if commit:
			frappe.db.commit()
	return changed


def run(confirm=None):
	"""Mask this copy and mark it."""
	_guard(confirm)
	changed = mask()
	frappe.db.set_default(MARK, str(frappe.utils.now_datetime()))
	frappe.db.commit()
	frappe.clear_cache()
	print(f"Masked {sum(changed.values())} values. The copy is marked: {frappe.db.get_default(MARK)}")
	print("Attached files (public and private) are NOT rewritten: check or remove them.")


def is_masked() -> bool:
	return bool(frappe.db.get_default(MARK))
