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
| Estate Office | Yes | Day-to-day resident/unit admin, no financial-ledger access |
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
| Unit Occupant | read/write/create | read/write/create | read only | none |
| Customer | read/write/create | read/write/create | read/write/create | none |
| Contact | read/write/create | read/write/create | read/write/create | none |
| Sales Invoice | *(none directly)* | read/write/create/submit/cancel | read/write/create/submit | none |
| Payment Entry | *(none directly)* | read/write/create/submit/cancel | read/write/create/submit | none |
| GL Entry | **none** | *(via Accounts Manager)* | *(via Accounts User)* | none |
| Journal Entry | **none** | *(via Accounts Manager)* | *(via Accounts User)* | none |

Estate Office deliberately has no row at all for GL Entry / Payment Entry /
Journal Entry — Frappe permissions are opt-in per role, so simply never
granting access is enough; there's nothing to "revoke."

**Delete is off** (`delete: 0`) on every Custom DocPerm row above, on
Customer/Contact/Unit/Unit Occupant/Sales Invoice/Payment Entry, matching
"history is never destroyed." **Caveat:** Estate Manager's Role Profile also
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
| Access Code | read/write/create (their own estate's) | read/write/create | read | **verification lookup only, not Desk access** |

### Security Gate

No Desk access at all (`desk_access: 0` on the Role itself). Once Access
Code exists, gate staff get a dedicated portal-style verification page +
API endpoint (not the Desk UI) to check a code — scoped narrowly to "is
this code valid right now," nothing else about the resident.

## Per-estate scoping (User Permission)

Estate staff get a custom `estate_company` field (Link → Company) on
`User`. Setting it triggers a `doc_events` hook
(`estate_ops.portal.user_scoping.apply_company_user_permission`, on
`after_insert`/`on_update`) that creates a matching `Company` User
Permission automatically — so staff only ever see their own estate's
records, without anyone having to remember to set this up by hand in
Permission Manager each time.

## Two-factor authentication

`after_install` sets `System Settings.enable_two_factor_auth = 1`. This
only affects **System Users** (Desk login) — residents are Website Users
and use WhatsApp magic links / portal password login instead, which is a
separate flow (see the main README's "Site config required" section and
the login design below).
