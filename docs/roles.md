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

### Access Code (built, Phase 3)

| DocType | Estate Office | Estate Manager | Estate Accountant | Security Gate | System Manager |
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

| DocType | Estate Office | Estate Manager | Estate Accountant | Security Gate |
|---|---|---|---|---|
| Levy Run | read | read/write/create | read/write/create | none |

### Security Gate

No Desk access (`desk_access: 0` on the Role). Gate staff are **Website Users**
with the Security Gate role. The page calls two
role-checked endpoints, `estate_ops.access.gate.lookup` and `.check_in`, which
return only: valid/invalid + reason, visitor description, unit, code type, time
left and uses remaining. Nothing about the resident. Estate Manager, Estate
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
| any of System Manager, Estate Manager, Estate Office, Estate Accountant (even together with Security Gate) | `/desk` |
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

Move-out and regrouping are **Estate Manager** actions (`portal/archive.py`, `portal/regroup.py`);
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

- **User types.** Estate Manager, Estate Office, Estate Accountant and System Manager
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

The message is "This action affects your own household. Another Estate Manager must do
it." (or "A System Manager…" if the estate has one Estate Manager). Someone else does
it and is recorded. Everything lands in the append-only **Staff Action Log**; the report
**Staff actions on related accounts** (Estate Manager / System Manager) lists the
refusals, actions done by another user, and every `Administrator` action. Writes and
overrides only, no views.

## Resident roles inside a household (Deputy)

| Role | Portal login | Billing / Pay | Issues | USERS / ADD / REMOVE | Codes |
|---|---|---|---|---|---|
| Primary Resident | yes | yes | yes | yes | yes (special only if granted) |
| Deputy (one per unit, optional) | yes (own login) | yes | yes | yes, but cannot remove or demote the Primary Resident, and cannot appoint or remove a Deputy | yes (special only if granted separately) |
| Household / Staff | no | no | no (declined) | no | CODE, CODES, CODES REPORT, SPECIAL if granted |

- **Appoint / remove a Deputy:** the Primary Resident (portal Household page, or WhatsApp `DEPUTY <n or phone>` / `DEPUTY REMOVE`, then YES), or Estate Office / Estate Manager from the Unit's **Deputy** menu. The person must be a verified active Household or Staff member. Who did it and when is stamped on the Unit Occupant row (`role_changed_by/on`); the person is told.
- **Change Primary Resident:** Estate Manager only, from the Unit, with a reason. The old Primary Resident becomes Deputy, any old Deputy becomes Household, the Customer and its balance do not change. The self-dealing guard refuses it for a manager's own household (role changes are watched fields).
- **Move-out:** moving out the Primary Resident moves out the whole household; moving out a Deputy, Household or Staff member on their own affects only them.

### Infraction and Infraction Type

| Doctype | Estate Office | Estate Manager | System Manager | Estate Accountant |
|---|---|---|---|---|
| Infraction | propose, edit and withdraw (create/write) | create/write, **declare** (raises the invoice), withdraw, **reverse with a credit note** | same | read |
| Infraction Type (optional report tag, no amounts) | read | read/write/create/delete | same | read |

### Payments (Phase 5)

| Doctype | Estate Office | Estate Manager | System Manager | Estate Accountant |
|---|---|---|---|---|
| Estate Payment Gateway (key, environment, mock mode) | none | none | create/write/delete, Test connection | read |
| Estate Settings > Payments (account, mode, demo testers, fee) | none | none | write | none |
| Gateway Transaction, Gateway Event, Gateway Change Log | none | read (transactions) | read | read |

Payment mode, the active account, the environment and the key are changed only by a System Manager; each
change is logged (never the key) and emailed to the System Managers.


## Estate Settings > LAWMA enabled
A permlevel-1 field (System Manager only, like the payment settings). An Estate Manager sees LAWMA's effects but cannot switch it.


## Gates
`Gate` (name, estate, Physical / Virtual, active): Estate Manager and System Manager can create and edit (Estate Manager creates the Virtual gates for a diversion and switches them off afterwards); Estate Office read-only; only System Manager can delete. A guard's own `default_gate` is on the User form (System Manager). Estate Settings > *Default gate* and *Notify the code issuer on check-in* are ordinary (permlevel 0) fields.
