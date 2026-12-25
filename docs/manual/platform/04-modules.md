# A4 · Modules and switchable functions

Applies to: main @ e87abf4, 25 Dec 2026  ·  Status: OUTLINE (headings and status markers only; text follows after review)

## The module table
_Status: derived from the code on main (`estate_ops/services.py`, Estate Settings JSON, hooks)._

| Key | What it does | Status | Default | Who can switch it | Depends on | What turns on and off with it | Data when switched off | Note / spec |
|---|---|---|---|---|---|---|---|---|
| core | Core estate operations: buildings, units, residents, issues, resident portal, Customer and invoicing | Live | on | Master (tenant type) | — | — | n/a: always on for an estate | — |
| `billing_enabled` | Monthly billing, suspension and reminders for residents (the estate's own charges) | Built, off by default | off | Client Administrator | core, charges set in default charges | invoice job, suspensions, reminders | Kept; resumes from the next run, no back-billing | — |
| approvals | President approval of waivers, discounts, write-offs, refunds (thresholds; changes to levies always wait) | Live | on (threshold 0 = every one waits) | Client Administrator (thresholds) | billing | approval requests | Kept | — |
| announcements | Notices to residents with approval, audience, reminders, attachments, archive | Live | on; Estate Office notices need approval | Client Administrator (see note 1) | core | notice pages, reminder job | Kept | — |
| message board tracking | Opened / acknowledged / response tracking per recipient | Coming | — | — | announcements | — | — | spec-rentals-module.md §17 (R4) |
| `service_access_codes` | Access codes, gate page, guard keys, gate sessions, check-in notices, access holds, QR | Live | estate on, rental off | Client Administrator, within what Master entitles | core | /gate, /my-estate/access-codes, CODE/SPECIAL commands, access-code charge | Kept; active codes expire after a confirmation naming how many | — |
| QR on codes (`send_code_qr_on_whatsapp`) | One picture (QR + code) per code; QR on the portal | Built, off by default | off | Client Administrator | access codes | code messages | Kept | — |
| guard key login (`guard_key_login_enabled`) | Guards sign in on /gate with a one-time key, not a password | Built, off by default | off | Client Administrator | access codes, WhatsApp | /gate sign-in | Kept | — |
| check-in notice (`notify_issuer_on_checkin`) | Tells the resident who issued a code when the guard confirms entry | Live | on | Client Administrator | access codes; sends only when notifications are on | gate check-in messages | Kept | — |
| access hold (`enable_access_hold`) | Hold a unit's access-code service; optional pause of the access-code charge | Live | on | Client Administrator | access codes | hold actions, charge pause | Kept | — |
| `service_move_out` | Move-out workflow, exit form, optional landlord clearance, debt transfer, credit refund | Live | estate on, rental off | Client Administrator, within entitlement | core | move-out pages and requests | Kept | — |
| short-let (`enable_short_let`) | Declare a unit a short-let: guests not onboarded or monitored as residents | Built, off by default | off | Client Administrator | core | short-let declaration | Kept | — |
| landlord portal (`enable_landlord_portal`) | Owners see their units, bills and payments under My properties | Built, off by default | off | Client Administrator | core | landlord pages | Kept | — |
| change of ownership (`enable_ownership_change`) | Owner submits a change of ownership after the Administrator allows it on a unit | Built, off by default | off (window 90 days) | Client Administrator | landlord portal | ownership change requests | Kept (history kept) | — |
| `service_fines` | Infractions, evidence and fines | Live | estate on, rental off | Client Administrator, within entitlement | billing | infraction pages, Fine charge | Kept | — |
| LAWMA (`lawma_enabled`) | LAWMA invoices, reminders, defaulter lists | Live | on | Flexsource only (permission level 1) | billing | LAWMA invoices, lists, Pay links | Kept | — |
| automatic notifications (`notifications_enabled`) | Master switch for every automatic notice on every channel | Built, off by default | off | Client Administrator (see note 2) | — | all automatic messages | n/a | — |
| Paystack payments (`payment_mode`) | Pay buttons: Off, Demo (listed testers), Live; environment test or live | Live | Off | Flexsource only (permission level 1; the environment by registry) | a gateway account, a subaccount | Pay buttons, sessions, webhooks | Kept; sessions already issued still settle | — |
| Pay with Transfer | A one-time transfer account per payment (window `transfer_session_minutes`) | Live | with payments | Flexsource only | Paystack payments | transfer page | Kept | — |
| missed-payment checks (`reconcile_enabled`) | Asks Paystack about payments a missed webhook did not report | Live | on, every 10 min | Flexsource only (permission level 2) | Paystack payments | reconcile job | Kept | — |
| licence credit (Flow/Annual/Own) | Plans, monthly debit, sweep, statements, Tax Invoices, receipts, renewal invoices, pay links | Live | per signed licence | Flexsource only (licence) | hooks | /subscription-credit, jobs | n/a | — |
| WhatsApp | Message sending, templates, commands over WhatsApp | Built, off by default (sending needs Meta secrets; phase 2 branch not merged) | off | Flexsource sets the number; client switches notifications | Meta app secret, approved templates | all WhatsApp messages and commands | Kept | Q12 templates under review |
| entitlements | Signed per-tenant list of modules a tenant may use | Coming | tenant-type base set | Flexsource only | — | — | — | phase 5 (branch, not merged) |
| rentals (key `rentals`) | Properties, leases, rent schedule, reviews, quit notices, exit certificates | Coming | off | Flexsource only (Master flag) | entitlements, payee subaccounts | — | — | spec-rentals-module.md |
| console v1 / v2 | Read-only screens; actions including module switches and New client | Coming | — | Operators | — | — | — | spec-multitenancy.md phase 8 |

**Notes to verify (found while reading the code):**
1. The Announcements section of Estate Settings is *labelled* "only the System Manager changes these", but its fields carry permission level 0, which the Estate Administrator can write. Which is intended?
2. `notifications_enabled` has permission level 0 (Estate Administrator may switch it on). Should switching on every automatic notice be Flexsource-only, like `payment_mode`?
3. Only three switches are in the code's `SERVICES` table (access codes, fines, move-out); the `enable_*` and other switches are plain Estate Settings fields that the code checks one by one. Entitlements (what the Master allows) are not built: today a tenant's type (`estavo_tenant_type`) gives it its set, and the Estate Administrator can still switch inside that set.


## Enabling and disabling today (commands)
_Status: **Live**_
_(to write)_

## Enabling and disabling in console v2
_Status: **Coming**_
_(to write)_

## What happens to data when a module is switched off
_Status: **Live**_
_(to write)_
