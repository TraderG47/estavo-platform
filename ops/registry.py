#!/usr/bin/env python3
"""The ESTAVO tenant registry: ops/tenants/<id>.yaml, one file per tenant. No secrets, ever.

    registry.py validate                      check every file; exit 1 and list the problems if any
    registry.py list [--bench B]              one line per tenant: id, site, short code, type, bench, status
    registry.py get <id> <field>              one value, dotted paths allowed (company.name, whatsapp.waba_id)
    registry.py site-map --bench B [--out F] [--admin]  the nginx `map $host $estavo_site` for every tenant on bench B
                                              (--admin: the admin frontend's map of <tenant-id>.admin.flexsource.internal)

Every command validates the whole registry first and refuses to work from an invalid one, so a duplicate short code
or domain can never reach provisioning or routing.
"""
import argparse
import datetime
import os
import pathlib
import re
import sys
import tempfile

import yaml

OPS = pathlib.Path(__file__).resolve().parent
TENANTS = OPS / "tenants"
PLATFORM = OPS / "platform.yaml"

ID = re.compile(r"^[a-z][a-z0-9-]{1,30}[a-z0-9]$")
SHORT_CODE = re.compile(r"^[A-Z]{3,4}$")  # the payment reference prefix: "DEM-..." (spec section 5)
DOMAIN = re.compile(r"^(?=.{4,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
R2_PREFIX = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
DIGITS = re.compile(r"^\d{5,20}$")
E164 = re.compile(r"^\+[1-9]\d{7,14}$")  # a WhatsApp number as written in the registry: +2347070000939
WA_EVENTS = ("assigned", "released", "transferred_in", "transferred_out")
WA_LOG_KEYS = {"at", "event", "phone_number", "phone_number_id", "by", "reason"}
WA_LOG_OPTIONAL = {"other_tenant", "reuse_confirmed"}
# Values that look like credentials: Meta tokens, Paystack keys, PEM blocks, long opaque strings.
SECRET_VALUE = re.compile(r"^(EAA[A-Za-z0-9]{20,}|sk_(live|test)_|pk_(live|test)_|sandbox_sk_|-----BEGIN)|^[A-Za-z0-9+/_=-]{40,}$")

# The schema: every key a tenant file may hold. Anything else (a "token", a "password"...) is refused.
SCHEMA = {
	"id": "required", "display_name": "required", "short_code": "required", "tenant_type": "required",
	"bench": "required", "site_name": "required", "extra_domains": "optional", "status": "required",
	"staging": "optional", "training_of": "optional", "notes": "optional", "prefix_locked": "optional", "licences": "optional", "licence_auto_renew": "optional", "entitlements": "optional",
	"whatsapp_log": "optional",
	"company": {"name": "optional", "country": "optional", "currency": "optional", "time_zone": "optional"},
	"whatsapp": {"phone_number_id": "optional", "phone_number": "optional", "waba_id": "optional", "waba": "optional", "test_number": "optional",
	             "staging_real_number": "optional", "note": "optional"},
	"payments": {"provider": "optional", "environment": "optional", "allow_no_subaccount": "optional", "environment_log": "optional"},
	"backup": {"r2_prefix": "optional"},
	"netavo": {"connection_id": "optional"},
	"billing_approval": {"approver": "optional", "date": "optional", "document": "optional"},
}
TENANT_TYPES = ("estate", "rental")
STATUSES = ("active", "suspended")
WABA_OWNERS = ("flexsource", "estate")  # Flexsource's WABA (shared estavo_* templates) or the estate's own (spec 5)
PROVIDERS = ("paystack",)  # Paystack only: every tenant is on the shared Flexsource account (spec section 6)
COMPANY_DEFAULTS = {"country": "Nigeria", "currency": "NGN", "time_zone": "Africa/Lagos"}


class RegistryError(Exception):
	def __init__(self, problems):
		super().__init__("\n".join(problems))
		self.problems = problems


def load_platform(path=PLATFORM) -> dict:
	data = yaml.safe_load(path.read_text()) if path.exists() else {}
	return data or {}


def load(tenants_dir=TENANTS, platform_path=PLATFORM, committed=None) -> dict:
	"""{id: tenant} with defaults filled in, or RegistryError listing every problem found."""
	problems, tenants = [], {}
	files = sorted(pathlib.Path(tenants_dir).glob("*.y*ml"))
	if not files:
		problems.append(f"no tenant files in {tenants_dir}")
	for path in files:
		where = path.name
		if path.suffix != ".yaml":
			problems.append(f"{where}: use the .yaml extension")
			continue
		try:
			data = yaml.safe_load(path.read_text())
		except yaml.YAMLError as e:
			problems.append(f"{where}: not valid YAML ({e.__class__.__name__})")
			continue
		if not isinstance(data, dict):
			problems.append(f"{where}: must be a mapping")
			continue
		problems += [f"{where}: {p}" for p in _check_one(data, path.stem)]
		tenants[data.get("id") or path.stem] = data
	platform = load_platform(platform_path)
	problems += _check_across(tenants, platform)
	before = committed_tenants(tenants_dir) if committed is None else committed
	problems += check_locks(tenants, before)
	problems += check_number_moves(tenants, before, platform)
	if problems:
		raise RegistryError(problems)
	for t in tenants.values():
		_fill_defaults(t)
	return tenants


def _check_keys(data: dict, schema: dict, prefix=""):
	for key, value in data.items():
		name = prefix + str(key)
		if key not in schema:
			yield f"unknown key {name!r} (the registry holds no secrets and no free-form keys)"
		elif isinstance(schema[key], dict):
			if value is None:
				continue
			if not isinstance(value, dict):
				yield f"{name} must be a mapping"
			else:
				yield from _check_keys(value, schema[key], name + ".")
	for key, rule in schema.items():
		if rule == "required" and data.get(key) in (None, ""):
			yield f"missing {prefix}{key}"


def _scalars(data, prefix=""):
	for key, value in (data or {}).items():
		if isinstance(value, dict):
			yield from _scalars(value, f"{prefix}{key}.")
		elif isinstance(value, list):
			for i, v in enumerate(value):
				yield f"{prefix}{key}[{i}]", v
		else:
			yield prefix + str(key), value


def _check_one(t: dict, stem: str) -> list:
	p = list(_check_keys(t, SCHEMA))
	for name, value in _scalars(t):
		if isinstance(value, str) and SECRET_VALUE.search(value.strip()):
			p.append(f"{name} looks like a credential: secrets never go in the registry")
	tid = t.get("id")
	if tid is not None and (not isinstance(tid, str) or not ID.match(tid)):
		p.append(f"id {tid!r} must be lowercase letters, digits and dashes")
	if tid is not None and tid != stem:
		p.append(f"id {tid!r} must match the file name ({stem}.yaml)")
	sc = t.get("short_code")
	if sc is not None and (not isinstance(sc, str) or not SHORT_CODE.match(sc)):
		p.append(f"short_code {sc!r} must be 3-4 capital letters (the payment reference prefix, used as '{sc}-')")
	elif isinstance(sc, str):
		company_name = (t.get("company") or {}).get("name") or t.get("display_name")
		if isinstance(company_name, str) and not related(sc, company_name):
			p.append(f"short_code {sc!r} must relate to the company {company_name!r}: its first letter, then letters in order from the name")
	cid = (t.get("netavo") or {}).get("connection_id") if isinstance(t.get("netavo"), dict) else None
	if cid is not None and not (isinstance(cid, str) and re.fullmatch(r"[A-Za-z0-9_-]{3,80}", cid)):
		p.append("netavo.connection_id is the webhook subscription id NETAVO gave: letters, digits, dashes and underscores (3-80), written in quotes")
	if t.get("training_of") is not None:
		src = t["training_of"]
		if not (isinstance(src, str) and ID.match(src)):
			p.append("training_of is the id of the client this practice site copies")
		elif t.get("id") != f"{src}-training":
			p.append(f"training_of {src!r}: a practice site's id is {src}-training")
		if t.get("staging") is not True:
			p.append("training_of: a practice site is always staging: true")
	if t.get("prefix_locked") is not None and not isinstance(t["prefix_locked"], bool):
		p.append("prefix_locked must be true or false")
	if t.get("tenant_type") is not None and t["tenant_type"] not in TENANT_TYPES:
		p.append(f"tenant_type must be one of {', '.join(TENANT_TYPES)}")
	if t.get("status") is not None and t["status"] not in STATUSES:
		p.append(f"status must be one of {', '.join(STATUSES)}")
	if t.get("bench") is not None and not (isinstance(t["bench"], str) and ID.match(t["bench"])):
		p.append("bench must be a host name such as billing-main")
	if t.get("staging") is not None and not isinstance(t["staging"], bool):
		p.append("staging must be true or false")
	site = t.get("site_name")
	if site is not None and not (isinstance(site, str) and DOMAIN.match(site)):
		p.append(f"site_name {site!r} must be a lowercase domain name (the site is named after its primary domain)")
	extra = t.get("extra_domains") or []
	if not isinstance(extra, list):
		p.append("extra_domains must be a list")
		extra = []
	for d in extra:
		if not (isinstance(d, str) and DOMAIN.match(d)):
			p.append(f"extra domain {d!r} must be a lowercase domain name")
	names = [d for d in extra if isinstance(d, str)]
	if len(set(names)) != len(names) or site in names:
		p.append("extra_domains repeats a domain (or repeats site_name)")
	wa = t.get("whatsapp") or {}
	for key in ("phone_number_id", "waba_id"):
		v = wa.get(key)
		if v is not None and not DIGITS.match(str(v)):
			p.append(f"whatsapp.{key} must be digits (Meta's numeric id), written in quotes")
		if v is not None and not isinstance(v, str):
			p.append(f"whatsapp.{key} must be quoted (a YAML number would lose digits)")
	p += _check_whatsapp(wa, bool(t.get("staging")))
	p += _check_wa_log(t.get("whatsapp_log"))
	pay = t.get("payments") or {}
	if pay.get("provider") is not None and pay["provider"] not in PROVIDERS:
		p.append(f"payments.provider must be one of {', '.join(PROVIDERS)} (or left empty)")
	env = pay.get("environment", "test")
	if env not in ("test", "live"):
		p.append("payments.environment must be test or live")
	elif env == "live":
		# spec 6, phase 3b: only ESTAVO Master switches a tenant to live, by ops/tenant.py paystack-environment, which logs it
		log = pay.get("environment_log") or []
		last = log[-1] if isinstance(log, list) and log and isinstance(log[-1], dict) else {}
		if t.get("staging"):
			p.append("payments.environment: a staging tenant is never live")
		if pay.get("allow_no_subaccount"):
			p.append("payments.environment: live cannot be combined with allow_no_subaccount")
		if last.get("to") != "live" or not str(last.get("requested_by") or "").strip():
			p.append("payments.environment: live is set only by ops/tenant.py paystack-environment (its environment_log entry is missing)")
	if "allow_no_subaccount" in pay:
		if not isinstance(pay["allow_no_subaccount"], bool):
			p.append("payments.allow_no_subaccount must be true or false")
		elif pay["allow_no_subaccount"] and not t.get("staging"):
			p.append("payments.allow_no_subaccount is for staging tenants only (test payments while Paystack KYC is pending)")
	p += _check_billing_approval(t.get("billing_approval"))
	p += _check_licences(t.get("licences"))
	p += _check_entitlements(t.get("entitlements"))
	prefix = (t.get("backup") or {}).get("r2_prefix")
	if prefix is not None and not (isinstance(prefix, str) and R2_PREFIX.match(prefix)):
		p.append(f"backup.r2_prefix {prefix!r} must be lowercase letters, digits and dashes")
	return p


LICENCE_KEYS = {"serial", "method", "mode", "start", "expiry", "grace_weeks", "issued_at", "issuer", "kid", "sha256",
                "requested_by"}
LICENCE_OPTIONAL = {"plan", "licensed_units"}  # entries from the licence wallet on (21 Dec); older ones have neither
SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
ENTITLEMENT_KEYS = {"serial", "grants", "issued_at", "issuer", "kid", "sha256", "requested_by"}


def _check_billing_approval(a) -> list:
	"""The client's approval of what it will pay (who, when, which document): licence wallet spec section 2 (Q40). Optional in
	the registry; ops/license.py refuses a customer's plan licence without it."""
	if a is None:
		return []
	if not all(isinstance(a.get(k), str) and a[k].strip() for k in ("approver", "date", "document")):
		return ["billing_approval needs approver, date and document (all text)"]
	try:
		datetime.date.fromisoformat(a["date"])
	except ValueError:
		return ["billing_approval.date must be a date (YYYY-MM-DD), written in quotes"]
	return []


def _check_licences(entries) -> list:
	"""The licence log (written by ops/license.py): a list of the licences issued, oldest first, never edited."""
	if entries is None:
		return []
	if not isinstance(entries, list):
		return ["licences must be a list (written by ops/license.py)"]
	p, serials = [], set()
	for i, e in enumerate(entries):
		if not isinstance(e, dict) or not (LICENCE_KEYS <= set(e) <= LICENCE_KEYS | LICENCE_OPTIONAL):
			p.append(f"licences[{i}] must have exactly the keys {sorted(LICENCE_KEYS)} (plus, optionally, {sorted(LICENCE_OPTIONAL)})")
			continue
		if e["serial"] in serials:
			p.append(f"licences[{i}]: serial {e['serial']} is repeated")
		serials.add(e["serial"])
		if not SHA256.match(str(e["sha256"])):
			p.append(f"licences[{i}]: sha256 must be 'sha256:' and 64 hex digits")
	return p


def _check_entitlements(entries) -> list:
	"""The entitlements log (written by ops/license.py for ops/features.py): every document issued, oldest first."""
	if entries is None:
		return []
	if not isinstance(entries, list):
		return ["entitlements must be a list (written by ops/features.py)"]
	p, serials = [], set()
	for i, e in enumerate(entries):
		if not isinstance(e, dict) or set(e) != ENTITLEMENT_KEYS:
			p.append(f"entitlements[{i}] must have exactly the keys {sorted(ENTITLEMENT_KEYS)}")
			continue
		if e["serial"] in serials:
			p.append(f"entitlements[{i}]: serial {e['serial']} is repeated")
		serials.add(e["serial"])
		if not isinstance(e["grants"], list) or not all(isinstance(g, str) for g in e["grants"]):
			p.append(f"entitlements[{i}]: grants must be a list of feature keys")
		if not SHA256.match(str(e["sha256"])):
			p.append(f"entitlements[{i}]: sha256 must be 'sha256:' and 64 hex digits")
	return p


def append_entitlements(tid: str, entry: dict, tenants_dir=TENANTS):
	"""Add one entitlements document to the tenant's log, keeping the file's layout; the registry must stay valid."""
	path = pathlib.Path(tenants_dir) / f"{tid}.yaml"
	before = path.read_text()
	entry = dict(entry, sha256=entry["sha256"] if str(entry["sha256"]).startswith("sha256:") else f"sha256:{entry['sha256']}")
	block = "  - " + "\n    ".join(f"{k}: {yaml.safe_dump(entry[k], default_flow_style=True).strip().removesuffix(chr(10) + '...')}" for k in sorted(ENTITLEMENT_KEYS)) + "\n"
	text = before if before.endswith("\n") else before + "\n"
	if not any(line.startswith("entitlements:") for line in text.splitlines()):
		text += "entitlements:   # written by ops/features.py: every entitlements document issued, oldest first. Never edit by hand.\n"
	path.write_text(text + block)
	try:
		load(tenants_dir, pathlib.Path(tenants_dir).parent / "platform.yaml", committed={})
	except RegistryError:
		path.write_text(before)
		raise


def current_grants(t: dict):
	"""The grants of the tenant's newest entitlements document in the registry, or None if it has none."""
	entries = t.get("entitlements") or []
	return sorted(entries[-1]["grants"]) if entries else None


def append_licence(tid: str, entry: dict, tenants_dir=TENANTS):
	"""Add one licence to the tenant's log, keeping the file's comments and layout; the registry must stay valid."""
	path = pathlib.Path(tenants_dir) / f"{tid}.yaml"
	before = path.read_text()
	entry = dict(entry, sha256=entry["sha256"] if str(entry["sha256"]).startswith("sha256:") else f"sha256:{entry['sha256']}")
	block = "  - " + "\n    ".join(f"{k}: {yaml.safe_dump(entry[k], default_flow_style=True).strip().removesuffix(chr(10) + '...')}" for k in sorted(LICENCE_KEYS)) + "\n"
	path.write_text(append_to_list_section(before, "licences",
		"licences:   # written by ops/license.py: every licence issued, oldest first. Never edit by hand.", block))
	try:
		load(tenants_dir, pathlib.Path(tenants_dir).parent / "platform.yaml", committed={})
	except RegistryError:
		path.write_text(before)
		raise



def _check_whatsapp(wa: dict, staging: bool) -> list:
	"""One number = one estate (spec 5). No number: the tenant is email-only. A staging tenant uses Meta's test
	number from the app dashboard, never a real one; a customer tenant never uses a test number."""
	p = []
	waba, test, real = wa.get("waba"), wa.get("test_number"), wa.get("staging_real_number")
	if waba is not None and waba not in WABA_OWNERS:
		p.append(f"whatsapp.waba must be one of {', '.join(WABA_OWNERS)}")
	for key, value in (("test_number", test), ("staging_real_number", real)):
		if value is not None and not isinstance(value, bool):
			p.append(f"whatsapp.{key} must be true or false")
	if not wa.get("phone_number_id"):
		if wa.get("waba_id") or wa.get("phone_number") or waba or test or real:
			p.append("whatsapp: phone_number, waba_id, waba and test_number go with a phone_number_id (no number: email-only)")
		return p
	number = wa.get("phone_number")
	if not number:
		p.append("whatsapp: a phone_number_id needs its phone_number in E.164 (+2347070000939): both are checked for uniqueness")
	elif not (isinstance(number, str) and E164.match(number)):
		p.append(f"whatsapp.phone_number {number!r} must be E.164 written in quotes: '+', country code, number, no spaces")
	if waba is None:
		p.append("whatsapp: a phone_number_id needs its waba (flexsource or estate)")
	if waba == "estate" and not wa.get("waba_id"):
		p.append("whatsapp: an estate-owned WABA needs its waba_id")  # Flexsource's WABA id may follow later
	if test and real:
		p.append("whatsapp: test_number and staging_real_number exclude each other")
	if staging and not (test or real):
		p.append("whatsapp: a staging tenant uses Meta's test number (test_number: true), or a real number only as a "
		         "recorded exception (staging_real_number: true with a note)")
	if real and not (isinstance(wa.get("note"), str) and wa["note"].strip()):
		p.append("whatsapp: staging_real_number needs a note saying where the number goes next")
	if not staging and (test or real):
		p.append("whatsapp: a customer tenant never has test_number or staging_real_number")
	return p


def normalise_number(value) -> str:
	"""A phone number in one form for comparing: no spaces, dots, dashes or brackets; 00 becomes +. '' if none."""
	if value in (None, ""):
		return ""
	s = re.sub(r"[\s().-]", "", str(value))
	return "+" + s[2:] if s.startswith("00") else s


def _check_wa_log(log) -> list:
	"""whatsapp_log: who assigned, released or transferred this tenant's number, when and why (ops/tenant.py writes it)."""
	if log is None:
		return []
	if not isinstance(log, list):
		return ["whatsapp_log must be a list (written by ops/tenant.py, never by hand)"]
	p = []
	for i, e in enumerate(log):
		if not isinstance(e, dict) or not WA_LOG_KEYS <= set(e) or set(e) - WA_LOG_KEYS - WA_LOG_OPTIONAL:
			p.append(f"whatsapp_log[{i}] must have the keys {sorted(WA_LOG_KEYS)} (and optionally {sorted(WA_LOG_OPTIONAL)})")
			continue
		if e["event"] not in WA_EVENTS:
			p.append(f"whatsapp_log[{i}].event must be one of {', '.join(WA_EVENTS)}")
		if e["event"].startswith("transferred") and not e.get("other_tenant"):
			p.append(f"whatsapp_log[{i}]: a transfer names the other tenant")
	return p


def released_numbers(platform: dict) -> list:
	"""platform.yaml whatsapp_released: every number a tenant gave up, oldest first (ops/tenant.py whatsapp-release)."""
	return [e for e in (platform.get("whatsapp_released") or []) if isinstance(e, dict)]


def _same_number(a: dict, b: dict) -> bool:
	na, nb = normalise_number(a.get("phone_number")), normalise_number(b.get("phone_number"))
	ia, ib = str(a.get("phone_number_id") or ""), str(b.get("phone_number_id") or "")
	return bool((na and na == nb) or (ia and ia == ib))


def _check_reuse(tenants: dict, platform: dict) -> list:
	"""A released number goes to a tenant again only with --confirm: its log holds an assignment with
	reuse_confirmed: true later than the number's last release (residents of the old estate may still write to it)."""
	p = []
	released = released_numbers(platform)
	for tid, t in sorted(tenants.items()):
		wa = t.get("whatsapp") or {}
		if not wa.get("phone_number_id"):
			continue
		last = max((str(e.get("at")) for e in released if _same_number(e, wa)), default=None)
		if last is None:
			continue
		ok = any(isinstance(e, dict) and e.get("event") == "assigned" and e.get("reuse_confirmed") is True
		         and _same_number(e, wa) and str(e.get("at")) >= last for e in t.get("whatsapp_log") or [])
		if not ok:
			p.append(f"{tid}: WhatsApp number {wa.get('phone_number') or wa.get('phone_number_id')} was released on {last}; "
			         "reusing it needs ops/tenant.py whatsapp-assign ... --confirm")
	return p


def check_number_moves(tenants: dict, committed: dict, platform: dict) -> list:
	"""A committed number leaves its tenant only through ops/tenant.py: released (platform history) or transferred
	(the new owner's log names the old one). Editing the files by hand is refused."""
	p = []
	released = released_numbers(platform)
	for tid, old in sorted(committed.items()):
		owa = (old or {}).get("whatsapp") or {}
		if not owa.get("phone_number_id"):
			continue
		cur = (tenants.get(tid) or {}).get("whatsapp") or {}
		if cur.get("phone_number_id") and _same_number(cur, owa) and str(cur.get("phone_number_id")) == str(owa.get("phone_number_id")):
			continue
		ref = {"phone_number_id": owa.get("phone_number_id"), "phone_number": owa.get("phone_number")}
		if any(e.get("tenant") == tid and _same_number(e, ref) for e in released):
			continue
		if any(isinstance(e, dict) and e.get("event") == "transferred_in" and e.get("other_tenant") == tid and _same_number(e, ref)
		       for t in tenants.values() for e in t.get("whatsapp_log") or []):
			continue
		p.append(f"{tid}: its WhatsApp number {owa.get('phone_number') or owa.get('phone_number_id')} changed by hand; "
		         "use ops/tenant.py whatsapp-release or whatsapp-transfer")
	return p


# -- writing tenant and platform files, keeping their comments ------------------------------------------------------

def _section(lines: list, key: str):
	"""(start, end) of a top-level key's block in a YAML file's lines, or None."""
	for i, line in enumerate(lines):
		if line.startswith(f"{key}:"):
			j = i + 1
			while j < len(lines) and (lines[j].startswith((" ", "\t", "#")) or not lines[j].strip()):
				j += 1
			while j > i + 1 and not lines[j - 1].strip():  # trailing blank lines belong to the next block
				j -= 1
			return i, j
	return None


def set_section(text: str, key: str, block: str) -> str:
	"""Replace a top-level key's block (its line and indented lines) with block, or append block at the end."""
	lines = text.splitlines(keepends=True)
	if lines and not lines[-1].endswith("\n"):
		lines[-1] += "\n"
	span = _section(lines, key)
	new = block if block.endswith("\n") else block + "\n"
	if span is None:
		return "".join(lines) + new
	return "".join(lines[:span[0]]) + new + "".join(lines[span[1]:])


def append_to_list_section(text: str, key: str, header: str, item: str) -> str:
	"""Add one list item to a top-level list block (created with header if missing), at the end of that block."""
	lines = text.splitlines(keepends=True)
	if lines and not lines[-1].endswith("\n"):
		lines[-1] += "\n"
	span = _section(lines, key)
	if span is None:
		return "".join(lines) + header + "\n" + item
	return "".join(lines[:span[1]]) + item + "".join(lines[span[1]:])


def flow(entry: dict, keys) -> str:
	"""One list item, a key per line, values in YAML flow style."""
	return "  - " + "\n    ".join(f"{k}: {yaml.safe_dump(entry[k], default_flow_style=True, width=1000).strip().removesuffix(chr(10) + '...').strip()}"
	                                for k in keys if k in entry) + "\n"


def related(code: str, company_name: str) -> bool:
	"""A prefix relates to its company: same first letter, and every letter appears in order in the name (DEM: Demo Estate; RNT: Rent Portal)."""
	letters = [c for c in company_name.upper() if "A" <= c <= "Z"]
	if not letters or code[:1] != letters[0]:
		return False
	it = iter(letters[1:])
	return all(c in it for c in code[1:])


def check_locks(tenants: dict, committed: dict) -> list:
	"""A prefix is permanent once the tenant has received a payment (prefix_locked: true in the committed registry):
	it cannot change, the lock cannot be removed, and the tenant cannot leave the registry (its prefix stays taken)."""
	p = []
	for tid, old in sorted(committed.items()):
		if not old.get("prefix_locked"):
			continue
		new = tenants.get(tid)
		if new is None:
			p.append(f"{tid}: has received payments (prefix {old.get('short_code')}- is locked); it cannot leave the registry: set status: suspended")
		elif new.get("short_code") != old.get("short_code"):
			p.append(f"{tid}: prefix {old.get('short_code')}- is locked (payments received); it cannot become {new.get('short_code')}-")
		elif not new.get("prefix_locked"):
			p.append(f"{tid}: prefix_locked cannot be removed once set")
	return p


def committed_tenants(tenants_dir=TENANTS, rev="HEAD") -> dict:
	"""The tenant files as committed at rev (git), for check_locks. Empty when there is no git or no commit."""
	import subprocess
	root = pathlib.Path(tenants_dir).resolve()
	try:
		top = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True).stdout.strip()
		rel = root.relative_to(top).as_posix()
		names = subprocess.run(["git", "-C", top, "ls-tree", "--name-only", f"{rev}:{rel}"], capture_output=True, text=True, check=True).stdout.split()
	except (subprocess.CalledProcessError, FileNotFoundError, ValueError):
		return {}
	out = {}
	for name in names:
		if name.endswith(".yaml"):
			text = subprocess.run(["git", "-C", top, "show", f"{rev}:{rel}/{name}"], capture_output=True, text=True).stdout
			data = yaml.safe_load(text) or {}
			if isinstance(data, dict):
				out[data.get("id") or name[:-5]] = data
	return out


def _check_across(tenants: dict, platform: dict) -> list:
	p = []
	seen = {}  # value -> owner, per kind

	def claim(kind, value, owner):
		if value in (None, ""):
			return
		key = (kind, str(value).lower() if kind != "short code" else str(value))
		if key in seen and seen[key] != owner:
			p.append(f"{kind} {value!r} is used by both {seen[key]} and {owner}")
		seen.setdefault(key, owner)

	reserved = {d.lower() for d in (platform.get("reserved_domains") or [])}
	flex_wabas = set()
	for tid, t in sorted(tenants.items()):
		claim("short code", t.get("short_code"), tid)
		for d in [t.get("site_name"), *(t.get("extra_domains") or [])]:
			claim("domain", d, tid)
			if isinstance(d, str) and d.lower() in reserved:
				p.append(f"{tid}: domain {d!r} is reserved for the platform")
		wa = t.get("whatsapp") or {}
		claim("WhatsApp phone_number_id", wa.get("phone_number_id"), tid)
		claim("WhatsApp number", normalise_number(wa.get("phone_number")), tid)
		if wa.get("waba") == "estate":  # an estate's own WABA is its alone; Flexsource's is shared
			claim("WhatsApp estate WABA", wa.get("waba_id"), tid)
		elif wa.get("waba") == "flexsource" and wa.get("waba_id"):
			flex_wabas.add(str(wa["waba_id"]))
		claim("NETAVO connection id", (t.get("netavo") or {}).get("connection_id"), tid)
		claim("R2 backup prefix", (t.get("backup") or {}).get("r2_prefix") or tid, tid)  # the default prefix is the id
	p += _check_reuse(tenants, platform)
	if len(flex_wabas) > 1:
		p.append(f"whatsapp: tenants on Flexsource's WABA name different waba_ids: {sorted(flex_wabas)}")
	for tid, t in sorted(tenants.items()):
		wa = t.get("whatsapp") or {}
		if wa.get("waba") == "estate" and str(wa.get("waba_id")) in flex_wabas:
			p.append(f"{tid}: whatsapp.waba_id is Flexsource's WABA, so waba must be flexsource")
	return p


def _fill_defaults(t: dict):
	t.setdefault("extra_domains", [])
	t["extra_domains"] = t["extra_domains"] or []
	t.setdefault("staging", False)
	company = t.get("company") or {}
	company.setdefault("name", t["display_name"])
	for k, v in COMPANY_DEFAULTS.items():
		company.setdefault(k, v)
	t["company"] = company
	t["whatsapp"] = t.get("whatsapp") or {}
	t["payments"] = t.get("payments") or {}
	t["backup"] = t.get("backup") or {}
	t["backup"].setdefault("r2_prefix", t["id"])


def site_map(tenants: dict, bench: str) -> str:
	"""nginx http-level map: Host -> site folder. Unknown hosts map to "" (the frontend answers 404)."""
	lines = [
		"# GENERATED by ops/registry.py site-map from ops/tenants/*.yaml. Do not edit: change the registry and regenerate.",
		f"# Bench: {bench}. An unknown Host maps to \"\" and gets a plain 404, never a default tenant.",
		"map $host $estavo_site {",
		'\tdefault "";',
	]
	for tid, t in sorted(tenants.items()):
		if t["bench"] != bench:
			continue
		for d in [t["site_name"], *t["extra_domains"]]:
			lines.append(f"\t{d}\t{t['site_name']};\t# {tid}")
	lines.append("}")
	return "\n".join(lines) + "\n"


ADMIN_DOMAIN = "admin.flexsource.internal"  # <tenant-id>.admin.flexsource.internal reaches that tenant's site on the admin channel (spec 4.3)


def admin_site_map(tenants: dict, bench: str, domain: str = ADMIN_DOMAIN, console_site: str | None = None) -> str:
	"""nginx http-level map for the admin frontend: <tenant-id>.<domain> -> site folder. Only these names; an unknown Host gets 404.
	A tenant's public domains are NOT in it, so the admin frontend never serves a site under its public name."""
	lines = [
		"# GENERATED by ops/registry.py site-map --admin from ops/tenants/*.yaml. Do not edit: change the registry and regenerate.",
		f"# Bench: {bench}. Admin hostnames only (spec 4.3); an unknown Host maps to \"\" and gets a plain 404.",
		"map $host $estavo_site {",
		'\tdefault "";',
	]
	for tid, t in sorted(tenants.items()):
		if t["bench"] == bench and t.get("status", "active") == "active":
			lines.append(f"\t{tid}.{domain}\t{t['site_name']};")
	if console_site:  # the Master console and the operators' single sign-on (spec 4.2, 4.4): only here, never on the public frontend
		lines.append(f"\tmaster.{domain}\t{console_site};\t# the console")
	lines.append("}")
	# Which backend serves the site: the console has its own container (the only one with the ops runner's key and socket), everything else the shared one.
	lines += ["map $estavo_site $estavo_backend {", "\tdefault backend-server;"]
	if console_site:
		lines.append(f"\t{console_site}\tconsole-server;\t# the console's own container")
	lines.append("}")
	return "\n".join(lines) + "\n"


def get(t: dict, field: str):
	value = t
	for part in field.split("."):
		if not isinstance(value, dict) or part not in value:
			raise KeyError(field)
		value = value[part]
	return value


def main(argv=None):
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	sub = ap.add_subparsers(dest="cmd", required=True)
	sub.add_parser("validate")
	ls = sub.add_parser("list")
	ls.add_argument("--bench")
	g = sub.add_parser("get")
	g.add_argument("tenant")
	g.add_argument("field")
	sm = sub.add_parser("site-map")
	sm.add_argument("--bench", required=True)
	sm.add_argument("--out")
	sm.add_argument("--admin", action="store_true", help="the admin frontend's map (<tenant-id>.admin.flexsource.internal)")
	args = ap.parse_args(argv)

	try:
		tenants = load()
	except RegistryError as e:
		print("Registry INVALID:", file=sys.stderr)
		for problem in e.problems:
			print("  - " + problem, file=sys.stderr)
		return 1

	if args.cmd == "validate":
		print(f"Registry valid: {len(tenants)} tenants.")
	elif args.cmd == "list":
		for tid, t in sorted(tenants.items()):
			if args.bench and t["bench"] != args.bench:
				continue
			print("\t".join([tid, t["site_name"], t["short_code"], t["tenant_type"], t["bench"], t["status"]]))
	elif args.cmd == "get":
		if args.tenant not in tenants:
			print(f"unknown tenant {args.tenant!r}", file=sys.stderr)
			return 2
		try:
			value = get(tenants[args.tenant], args.field)
		except KeyError:
			print(f"unknown field {args.field!r}", file=sys.stderr)
			return 2
		if isinstance(value, list):
			print("\n".join(map(str, value)))
		elif isinstance(value, bool):
			print("1" if value else "0")
		else:
			print("" if value is None else value)
	elif args.cmd == "site-map":
		text = (admin_site_map(tenants, args.bench, console_site=(load_platform().get("console") or {}).get("site_name"))
		        if args.admin else site_map(tenants, args.bench))
		if args.out:
			out = pathlib.Path(args.out)
			out.parent.mkdir(parents=True, exist_ok=True)
			fd, tmp = tempfile.mkstemp(dir=out.parent, prefix=".site-map.")
			with os.fdopen(fd, "w") as f:
				f.write(text)
			os.chmod(tmp, 0o644)
			os.replace(tmp, out)  # atomic: nginx never reads a half-written map
			print(f"wrote {out}")
		else:
			sys.stdout.write(text)
	return 0


if __name__ == "__main__":
	sys.exit(main())
