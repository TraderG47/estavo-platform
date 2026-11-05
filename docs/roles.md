# Roles & permissions

All of this ships as fixtures (`estate_ops/fixtures/role.json`,
`role_profile.json`, `custom_docperm.json`, plus the relevant entries in
`custom_field.json`) — applied automatically on install/migrate, version
controlled, not something to click together by hand in Desk.

## Roles

| Role | Desk access | Purpose |
|---|---|---|
| Estate Manager | Yes | Full estate oversight |
| Estate Accountant | Yes | Billing/financial, read-only on the household structure |
| Estate Office | Yes | Unit/Building/Occupant/Issue admin — no financial-ledger access |
| Security Gate | **No** | Gate staff — no back-office access at all |

## Role Profiles (bundle a custom role with standard ERPNext roles)

| Role Profile | Roles included |
|---|---|
| Estate Manager | Estate Manager, Accounts Manager, Sales Manager, Support Team |
| Estate Accountant | Estate Accountant, Accounts User |
| Estate Office | Estate Office |
| Security Gate | Security Gate |

## DocType permissions

| DocType | Estate Office | Estate Manager | Estate Accountant | Security Gate |
|---|---|---|---|---|
| Unit | read/write/create | read/write/create | **read only** | none |
| Block | read/write/create | read/write/create | read only | none |
| Building | read/write/create | read/write/create | read only | none |
| Unit Occupant | read/write/create | read/write/create | read only | none |
| Issue | read/write/create | *(via Support Team)* | none | none |
| Customer | **none directly** † | read/write/create | read/write/create | none |
| Contact | read/write (no create) ‡ | read/write/create | read/write/create | none |
| Sales Invoice | none | read/write/create/submit/cancel | read/write/create/submit | none |
| Payment Entry | none | read/write/create/submit/cancel | read/write/create/submit | none |
| Estate Settings | none | read/write/create | read only | none |
| GL Entry | **none** | *(via Accounts Manager)* | *(via Accounts User)* | none |
| Journal Entry | **none** | *(via Accounts Manager)* | *(via Accounts User)* | none |

† Estate Office creates Customer/Contact records through the **Onboard
Resident** action (`estate_ops.portal.onboarding.onboard_resident`), which
runs with `ignore_permissions=True` — so this works without granting
direct Desk-level Customer access, keeping Estate Office's footprint to
Unit/Building/Occupant/Issue (+ Contact, below) as scoped.

‡ Estate Office has **read + write on Contact** (no create/delete): Frappe's
email "To"-field autocomplete (`frappe.email.get_contact_list`) runs a
permission-checked `get_list` on Contact, and staff edit resident contact
details. Estate Manager and Estate Accountant have read/write/create.

Estate Office deliberately has no row at all for GL Entry / Payment Entry /
Journal Entry / Customer — Frappe permissions are opt-in per
role, so simply never granting access is enough; there's nothing to
"revoke."

**Delete is off** (`delete: 0`) on every Custom DocPerm row above, matching
"nothing is ever deleted." **Caveat:** Estate Manager's Role Profile also
bundles standard roles (Accounts Manager, Sales Manager) which carry their
own permissions on some of these doctypes in stock ERPNext — this fixture
only restricts the *new* custom roles, not the standard ones, since editing
standard roles would be a site-wide policy change beyond estate-specific
scope. The second safeguard — ERPNext refusing to delete documents with
linked transactions — still applies regardless.

### Levy Run & Access Code (not built yet)

Neither doctype exists yet, so there's nothing to attach a Custom DocPerm
to. Intended matrix once they exist, so there's no re-design needed later:

| DocType | Estate Office | Estate Manager | Estate Accountant | Security Gate |
|---|---|---|---|---|
| Levy Run | read | read/write/create | read/write/create | none |
| Access Code | read/write/create (authorising requesters) | read/write/create | read | **verification lookup only, not Desk access** |

### Security Gate

No Desk access at all (`desk_access: 0` on the Role itself). Once Access
Code exists, gate staff get a dedicated portal-style verification page +
API endpoint (not the Desk UI) to check a code — scoped narrowly to "is
this code valid right now, how many uses are left," nothing else about the
resident.

## Estate Settings (one row per Company)

Settings that used to be considered as Company custom fields now live in
their own doctype, `Estate Settings`, keyed 1:1 to Company
(`estate_ops.estate_ops.doctype.estate_settings.estate_settings.get_setting(company, fieldname)`
reads a value with a documented fallback default if no row exists yet for
that estate — so a newly-added Company isn't broken before anyone
configures it): `grace_days` (14), `max_code_requesters_per_unit` (3),
`standard_code_validity_options`, `standard_code_default_validity`,
`special_code_max_validity_days` (10), `special_code_max_uses` (12),
WhatsApp sender details, and branding (`brand_color`, used by the My Estate
portal page).

## Per-estate scoping (User Permission)

Estate staff get a custom `estate_company` field (Link → Company) on
`User`. Setting it triggers a `doc_events` hook
(`estate_ops.portal.user_scoping.apply_company_user_permission`, on
`after_insert`/`on_update`) that creates a matching `Company` User
Permission automatically — so staff only ever see their own estate's
records, without anyone having to remember to set this up by hand in
Permission Manager each time.

## Two-factor authentication & password policy

`after_install` (`estate_ops/install.py`) sets:
- `System Settings.enable_two_factor_auth = 1` — **System Users** only
  (Desk login). Residents are Website Users and use WhatsApp magic links /
  portal password login instead (separate flow — see the main README).
- `enable_password_policy = 1`, `minimum_password_score = 2` — explicit,
  not just relying on Frappe's current defaults.
- `session_expiry = 72:00` (tightened from Frappe's default ~7 days to 3).
- `login_with_email_link = 1`, `login_with_email_link_expiry = 10` — the
  core mechanism WhatsApp `LOGIN` reuses directly (see the main README).

## Custom DocPerm replaces standard permissions (read this before editing the fixture)

As soon as a doctype has **any** `Custom DocPerm` row, Frappe ignores that
doctype's standard `DocPerm` rows **entirely**. Shipping only the estate
roles' rows for a stock doctype therefore silently removes access from every
other role, including System Manager. This is what produced
"Insufficient Permission for Contact" in the email "To"-field autocomplete
for a System Manager (the Company `User Permission` was *not* involved —
Contact has no Company link field, so the Company restriction never
applies to it; `test_company_user_permission_does_not_block_contacts`
checks that for each estate role. The live site had no User Permissions at
all when this was diagnosed).

So `fixtures/custom_docperm.json` is exported **by parent doctype** (see
`hooks.py`) and, for each doctype it touches, contains:

- the estate roles' rows (above), **plus**
- a verbatim copy of that doctype's standard ERPNext v16 permissions
  (Contact, Customer, Issue, Sales Invoice, Payment Entry), **or** a
  System Manager row mirroring the app's own DocType JSON (Unit, Block,
  Building, Estate Settings).

Consequences:

- After an ERPNext upgrade that changes the standard permissions of one of
  those stock doctypes, the copies must be refreshed.
  `estate_ops.utils.test_role_permissions.TestCustomDocPermKeepsStandardPermissions`
  fails if any standard (role, permlevel) is missing or weaker in the
  Custom DocPerm set.
- Adding a Custom DocPerm fixture for a **new** doctype means also copying
  its standard rows and adding the doctype to the `parent` filter in
  `hooks.py`.
- Fixture import only inserts/updates by name; it never deletes. Removing a
  row from the JSON does not remove it from a live site.
