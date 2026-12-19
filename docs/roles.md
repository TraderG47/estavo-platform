# Roles & permissions

> **The role set is in spec section 10** (`docs/spec-multitenancy.md`): Estate President (governance: reads everything,
> approves, appoints Estate Administrators), Estate Administrator, Estate Office, Finance Office, Auditor (read-only),
> Security Gate, and the portal roles Landlord and Resident; ESTAVO Master above all. A role assigns only roles below its
> own level. Where this page differs from section 10, section 10 holds.

All of this ships as fixtures (`estate_ops/fixtures/role.json`,
`role_profile.json`, `custom_docperm.json`, plus the relevant entries in
`custom_field.json`) — applied automatically on install/migrate, version
controlled, not something to click together by hand in Desk.

## Roles

| Role | Desk access | Purpose |
|---|---|---|
| Estate Administrator | Yes | Full estate oversight |
| Finance Office | Yes | Billing/financial, read-only on the household structure |
| Estate Office | Yes | Occupant/Issue admin; reads Blocks, Buildings and Units (edited by Estate Administrator, Estate President, System Manager) — no financial-ledger access |
| Security Gate | **No** | Gate staff — no back-office access at all |
| Auditor | Yes (Audit workspace only) | External auditors — read, print and export only (see *Auditor* below) |
| Payment Gateway Service | **No** | The login-disabled user that posts gateway payments (see *Payments*) |

## Role Profiles (bundle a custom role with standard ERPNext roles)

| Role Profile | Roles included |
|---|---|
| Estate Administrator | Estate Administrator, Accounts Manager, Sales Manager, Support Team |
| Finance Office | Finance Office, Accounts User |
| Estate Office | Estate Office |
| Security Gate | Security Gate |

## DocType permissions

| DocType | Estate Office | Estate Administrator | Finance Office | Security Gate |
|---|---|---|---|---|
| Unit | **read only** | read/write/create | **read only** | none |
| Block | **read only** | read/write/create | read only | none |
| Building | **read only** | read/write/create | read only | none |
| Unit Occupant | read/write/create | read/write/create | read only | none |
| Issue | read/write/create | *(via Support Team)* | none | none |
| Customer | **none directly** † | read/write/create | read/write/create | none |
| Contact | read/write (no create) ‡ | read/write/create | read/write/create | none |
| Sales Invoice | none | read/write/create/submit/cancel | read/write/create/submit | none |
| Payment Entry | none | read/write/create/submit/cancel | read/write/create/submit | none |
| Estate Settings | none | **read only** (including the Missed-payment checks) | read only | none |
| GL Entry | **none** | *(via Accounts Manager)* | *(via Accounts User)* | none |
| Journal Entry | **none** | *(via Accounts Manager)* | *(via Accounts User)* | none |

† Estate Office creates Customer/Contact records through the **Onboard
Resident** action (`estate_ops.portal.onboarding.onboard_resident`), which
runs with `ignore_permissions=True` — so this works without granting
direct Desk-level Customer access, keeping Estate Office's footprint to
Unit (read)/Occupant/Issue (+ Contact, below) as scoped.

‡ Estate Office has **read + write on Contact** (no create/delete): Frappe's
email "To"-field autocomplete (`frappe.email.get_contact_list`) runs a
permission-checked `get_list` on Contact, and staff edit resident contact
details. Estate Administrator and Finance Office have read/write/create.

Estate Office deliberately has no row at all for GL Entry / Payment Entry /
Journal Entry / Customer — Frappe permissions are opt-in per
role, so simply never granting access is enough; there's nothing to
"revoke."

**Delete is off** (`delete: 0`) on every Custom DocPerm row above, matching
"nothing is ever deleted." **Caveat:** Estate Administrator's Role Profile also
bundles standard roles (Accounts Manager, Sales Manager) which carry their
own permissions on some of these doctypes in stock ERPNext — this fixture
only restricts the *new* custom roles, not the standard ones, since editing
standard roles would be a site-wide policy change beyond estate-specific
scope. The second safeguard — ERPNext refusing to delete documents with
linked transactions — still applies regardless.

### Move-in / move-out, phase 2

| Action | Who |
|---|---|
| Cleared for exit (portal) | the unit's owner, with the landlord portal on |
| Override landlord clearance | **Estate President only** (not Administrator), with a reason; not for their own household |
| Record refund paid | Finance Office, System Manager; not for their own household |
| Declare / end short-let; Allow, approve, reject change of ownership | Estate Administrator, Estate President, System Manager; not for their own household |
| Submit change of ownership (portal) | the unit's current owner, while it is allowed |

Finance Office can read Move Out Requests (for refunds). Ownership Change Request: read for System Manager, Estate
Manager, Estate President, Estate Office and Auditor; nobody edits it by hand.

**Named system users** (disabled, no roles): `WhatsApp Service` (incoming WhatsApp messages) and `Resident Link
Service` (pay links and issue links). Records they change show them as "Last Edited By" instead of Guest.

### Access Code (built, Phase 3)

| DocType | Estate Office | Estate Administrator | Finance Office | Security Gate | System Manager |
|---|---|---|---|---|---|
| Access Code | read/write/create | read/write/create | read | **none on the doctype** (gate endpoints only) | full |

(Fixture rows, `parent = Access Code`, in `custom_docperm.json`.) Residents never
touch the doctype: they use WhatsApp `CODE` / `SPECIAL` / `CODES`. Staff issue
codes directly from the desk (Access Code > New, or
`estate_ops.access.service.issue_code_as_staff`) and can cancel an Active code
with the form's **Cancel code** button.

### Levy Run (not built yet)

Neither doctype exists yet, so there's nothing to attach a Custom DocPerm to.
Intended matrix once it exists, so there's no re-design needed later:

| DocType | Estate Office | Estate Administrator | Finance Office | Security Gate |
|---|---|---|---|---|
| Levy Run | read | read/write/create | read/write/create | none |

### Security Gate

No Desk access (`desk_access: 0` on the Role). Gate staff are **Website Users**
with the Security Gate role. The page calls two
role-checked endpoints, `estate_ops.access.gate.lookup` and `.check_in`, which
return only: valid/invalid + reason, visitor description, unit, code type, time
left and uses remaining. Nothing about the resident. Estate Administrator, Estate
Office and System Manager may also use the gate page.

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

## Where each user lands after login

Decided by `estate_ops/portal/landing.py` (the `get_website_user_home_page` hook),
**not** by `Role.home_page` (no Role has one; the Role fixture sets Security Gate's
to empty, and a patch clears it on existing sites):

| User's roles | Lands on |
|---|---|
| any of System Manager, Estate Administrator, Estate Office, Finance Office (even together with Security Gate) | `/desk` |
| **only** Security Gate (ignoring automatic roles All/Guest/Desk User) | `/gate` |
| resident (Customer role) | `/my-estate` |

Why a hook: Frappe picks the first of the user's roles that has a `home_page`, so a
role-level `/gate` sent everyone who merely *holds* Security Gate (e.g. the site
owner, who holds every estate role) to `/gate`. This is v16: Desk is `/desk/...`, not
`/app/...`.

## Occupancy model and WhatsApp menus by role

Occupant roles are **Primary Resident** (exactly one per occupied unit; key user and admin of that
unit only), **Household** and **Staff**. "Owner" and "Tenant" no longer exist as roles: the building's
owner (landlord) is recorded on the **Building** (Owner Customer, Owner Contact). `Unit.owner_occupied`,
`Unit.occupant` and `Unit.status` are worked out automatically from the Primary Resident.

| Command | Primary Resident | Household / Staff | Non-resident landlord |
|---|---|---|---|
| HELP | full menu | own commands only | HELP BALANCE STATEMENT PAY RECEIPT REPORT |
| BALANCE STATUS STATEMENT RECEIPT PAY | yes | billing decline | BALANCE STATEMENT PAY RECEIPT (owner-billed account only) |
| REPORT | yes | yes | yes (property issues) |
| CODE CODES CODES REPORT | yes | yes if authorised (own codes) | no |
| SPECIAL | if granted | if granted | no |
| USERS ADD REMOVE | yes | household decline | no |
| LOGIN RESET | yes | portal decline | no |

Numbered replies obey the same rules as typed words (the number is mapped to its command first). An
unknown command shows a member their restricted HELP and gives a landlord the landlord message. A
resident landlord is the Primary Resident of the unit they live in and has no rights in the other units of
their building. Code: `whatsapp/audience.py`, `whatsapp/commands.py`.

Move-out and regrouping are **Estate Administrator** actions (`portal/archive.py`, `portal/regroup.py`);
archive/purge of a Former Resident is **System Manager** only (`retention/archive.py`).
The portal is the Primary Resident's only: Household and Staff have no portal login.

## Portal login: which Contact is the user?

A Website User must belong to exactly one Contact: the unit's Primary Resident. (Release 05h bug:
the user was derived from the household's Customer name, so every verified member pointed at the same
user and /my-estate resolved it to a Household member and refused the real Primary Resident.)
`portal/context.get_portal_customer` now picks the Contact that is an *active* Primary Resident, using the
same definition as the WhatsApp menus (`access.service.get_occupancy`); the patch
`unlink_member_portal_users` unlinks members. `access/test_portal_login.py` drives real logins through the
WSGI app (password login and the WhatsApp LOGIN link) and checks /my-estate.

## Staff accounts (spec §7) and staff who are also residents (spec §7a)

- **User types.** Estate Administrator, Estate Office, Finance Office and System Manager
  users are **System Users** (desk). Security Gate users and residents are **Website
  Users**; the Security Gate role has Desk Access off and `/gate` checks the role
  server-side. A User validation (`portal/accounts_policy.py`) refuses a staff role on
  a Website User and a Security-Gate-only System User, and **removes** the Customer role
  from any staff or gate login on save (this also stops ERPNext's own hook, which adds
  Customer to any user whose email matches a Customer-linked Contact, from re-adding it).
  System Manager may sit on the same staff login as the estate roles.
- **Named accounts only.** One identified person per login; no shared "finance",
  "admin" or "office" logins. Audit fields (`authorised_by`, `special_codes_granted_by`)
  must name a real person.
- **`Administrator` is break-glass only.** Strong password in `~/gitops/secrets/`, not
  for day-to-day work. It is exempt from the self-dealing refusal, but every action it
  takes on a staff member's household is logged.
- **System Manager** is for the platform operators only, as named users. Estate staff
  never get it.
- **Integration users.** Each API integration gets its own user with only the roles it
  needs and an API key/secret; never a person's credentials. Webhooks (WhatsApp, Squad)
  authenticate by signature and need no user.
- **Two-factor authentication (pending).** TOTP (authenticator app) is configured as the
  method but **not enforced**. It must be enforced for System Users **before Phase 4
  billing goes live or before the WhatsApp master switch is turned on, whichever comes
  first**. Enrol each System User first, then enforce, so nobody is locked out.

### Staff who live in the estate

Two separate logins: a **staff login** (System User, work email, estate roles) and a
**resident login** (Website User, Customer role, personal or placeholder email, linked
Contact → Customer → Unit Occupant). The resident login is created by the normal
Website User step and **never reuses or alters a staff User**; if the Contact's email
belongs to a staff login, the placeholder email is used. **Contact → Staff Login
(User)** (`staff_user`) links the resident Contact to its staff login. Moving out
disables only the resident login; leaving the job disables only the staff login.

### Self-dealing guards (`portal/self_dealing.py`)

A staff user is *related* to a Customer when their `staff_user` Contact is linked to it
or is an active occupant (Primary Resident, Household or Staff) of a unit whose
occupant or owner Customer it is. Related staff are **refused**, whatever their role
(System Managers included):

- submitting or cancelling a Payment Entry or Journal Entry, a credit note, a write-off,
  or cancelling/amending an invoice, for their own Customer;
- adding, ending or re-authorising occupants of their own household, changing its
  `can_generate_codes` / `can_generate_special_codes`;
- setting `estate_status_override` on their own Customer;
- issuing an access code from the desk for their own unit.

The message is "This action affects your own household. Another Estate Administrator must do
it." (or "A System Manager…" if the estate has one Estate Administrator). Someone else does
it and is recorded. Everything lands in the append-only **Staff Action Log**; the report
**Staff actions on related accounts** (Estate Administrator / System Manager) lists the
refusals, actions done by another user, and every `Administrator` action. Writes and
overrides only, no views.

## Resident roles inside a household (Deputy)

| Role | Portal login | Billing / Pay | Issues | USERS / ADD / REMOVE | Codes |
|---|---|---|---|---|---|
| Primary Resident | yes | yes | yes | yes | yes (special only if granted) |
| Deputy (one per unit, optional) | yes (own login) | yes | yes | yes, but cannot remove or demote the Primary Resident, and cannot appoint or remove a Deputy | yes (special only if granted separately) |
| Household / Staff | no | no | no (declined) | no | CODE, CODES, CODES REPORT, SPECIAL if granted |

- **Appoint / remove a Deputy:** the Primary Resident (portal Household page, or WhatsApp `DEPUTY <n or phone>` / `DEPUTY REMOVE`, then YES), or Estate Office / Estate Administrator from the Unit's **Deputy** menu. The person must be a verified active Household or Staff member. Who did it and when is stamped on the Unit Occupant row (`role_changed_by/on`); the person is told.
- **Change Primary Resident:** Estate Administrator only, from the Unit, with a reason. The old Primary Resident becomes Deputy, any old Deputy becomes Household, the Customer and its balance do not change. The self-dealing guard refuses it for a manager's own household (role changes are watched fields).
- **Move-out:** moving out the Primary Resident moves out the whole household; moving out a Deputy, Household or Staff member on their own affects only them.

### Infraction and Infraction Type

| Doctype | Estate Office | Estate Administrator | System Manager | Finance Office |
|---|---|---|---|---|
| Infraction | propose, edit and withdraw (create/write) | create/write, **declare** (raises the invoice), withdraw, **reverse with a credit note** | same | read |
| Infraction Type (optional report tag, no amounts) | read | read/write/create/delete | same | read |

### Payments (Phase 5)

| Doctype | Estate Office | Estate Administrator | System Manager | Finance Office |
|---|---|---|---|---|
| Estate Payment Gateway (key, environment, mock mode) | none | none | create/write/delete, Test connection | read |
| Estate Settings > Payments (account, mode, demo testers, fee) | none | none | write | none |
| Gateway Transaction, Gateway Event, Gateway Change Log | none | read (transactions) | read | read |

Payment mode, the active account, the environment and the key are changed only by a System Manager; each
change is logged (never the key) and emailed to the System Managers.


## Estate Settings > LAWMA enabled
A permlevel-1 field (System Manager only, like the payment settings). An Estate Administrator sees LAWMA's effects but cannot switch it.


## Gates
`Gate` (name, estate, Physical / Virtual, active): Estate Administrator and System Manager can create and edit (Estate Administrator creates the Virtual gates for a diversion and switches them off afterwards); Estate Office read-only; only System Manager can delete. A guard's own `default_gate` is on the User form (System Manager). Estate Settings > *Default gate* and *Notify the code issuer on check-in* are ordinary (permlevel 0) fields.


## System Manager
Read and write at **every permission level** of every estate_ops doctype and of the estate-relevant ERPNext doctypes
(Customer, Issue, Payment Entry, Sales Invoice, Journal Entry, Account, Cost Center, Mode of Payment, Item, Bank Account,
Bank Transaction, Fiscal Year, Company). Create/submit/cancel/delete are not widened. Two groups stay **read-only for
everybody, System Manager included**, because they are the audit trail: **GL Entry** (the ledger is written only by posting
a voucher) and the system-written records **Staff Action Log, Gateway Event, Gateway Change Log, Gateway Transaction,
Resident Archive Log, Link Trace**. The own-household guards (`portal/self_dealing.py`) still apply to a System Manager; only
Administrator is exempt, and its actions are logged ("Done by Administrator"). The test
`test_a_system_manager_reads_and_writes_every_permission_level_of_the_estate_doctypes` enforces this as a real System Manager.

## Estate Settings: who sees and changes what
| Section (permission level) | System Manager | Estate Administrator | Finance Office / Office / Gate |
|---|---|---|---|
| Ordinary fields (0) | read/write | **read only** | Accountant read; others none |
| Payments, LAWMA switch (1) | read/write | none | none |
| Missed-payment checks (2) | read/write | **read only** | none |

The Missed-payment checks section sits straight after Payments on the form. (Before 12-01b the fixture shipped no
level-2 rows, so nobody could see it. A Custom DocPerm row set replaces the standard rows entirely, so every permission
level a doctype's fields use needs its own row: the tests `test_that_check_fails_without_the_permission_level_2_rows`
and `test_the_fixture_gives_the_system_manager_read_and_write_at_every_level_the_fields_use` guard this.)

## Payment Gateway Service (the gateway user)
`payment.gateway@kingsbayestate.com.ng`: System User, **login disabled**, no password, no API key; one role, plus Frappe's
automatic All and Desk User; Company User Permission; desk access off.

| DocType | read | write | create | submit | cancel |
|---|---|---|---|---|---|
| Payment Entry | yes | yes | yes | yes | no |
| Gateway Transaction, Gateway Event | yes | yes | yes | no | no |
| Gateway Status Change (child) | via parent | via parent | via parent | no | no |
| Sales Invoice, Customer, Account, Company, Cost Center, Mode of Payment, Fiscal Year, Unit, Estate Settings (level 0) | yes | no | no | no | no |

Estate Settings holds no secret in any level-0 field (no Password field; the keys live in Estate Payment Gateway, which
the role cannot read); a test checks this.

## Auditor
For external auditors. A read-only role: **no create, write, submit, cancel, delete or amend anywhere**.

| DocType | read | print | export | report |
|---|---|---|---|---|
| GL Entry, Journal Entry, Sales Invoice (incl. credit notes), Payment Entry | yes | yes | yes | yes |
| Bank Transaction, Bank Reconciliation Tool | yes | yes | yes | yes |
| Gateway Transaction, Gateway Event, Levy Run, Infraction | yes | yes | yes | yes |
| Customer (level 0 only: **not** the mirrored phone and email), Unit, Building, Block | yes | yes | yes | yes |
| Company, Account, Cost Center, Fiscal Year | yes | yes | yes | yes |

Reports: General Ledger (the *LAWMA Fees Payable* shortcut is a General Ledger filter), Trial Balance, Profit and Loss
Statement, Balance Sheet, Accounts Receivable, Collections vs Billed, Bank Reconciliation Statement.

**No access:** Estate Payment Gateway (and its Company table), User (own record readable, nothing editable), Role, Estate Settings,
WhatsApp Message Log, Estate Notification Log, Access Code, Access Code Use, Contact (denied by a permission hook, because the
automatic All role would otherwise leave a right behind), Gateway Change Log, Staff Action Log. `Customer.mobile_no` and
`email_id` (copies of the primary Contact's) are moved to permission level 1, which the auditor does not hold; every other
role that reads Customer keeps level-1 read.
Frappe's automatic **All** and **Desk User** roles remain on every System User and give only trivial personal rights (Notes,
ToDo and similar); the role itself grants nothing beyond the table.

**Desk:** desk access on, default workspace **Audit** (shortcuts to the records and reports above), every module except
Estate Ops blocked, and the estate's own workspaces are limited to staff roles, so the Audit workspace is the only one listed.

**Account rules** (`auditor/setup.py`, enforced on every User save): a named **System User**; this role only; a
mandatory **expiry date** (`auditor_expires_on`, a custom field on User); refused if the site's two-factor switch is off.
An hourly job disables an account past its date and signs it out; login and every request also refuse an expired account.
The auditor cannot change their own expiry, roles, modules or enabled flag. **2FA is required** for the role
(site switch on; only roles that ask for it are affected). **Access Log:** Frappe records prints, PDFs and list exports; a
request hook adds one row for each document opened, list or report read, and report export by an auditor.
No auditor user is created by the release. To add one: Users > New, role *Auditor* only, an expiry date, then ask
them to set up their authenticator at first login.
