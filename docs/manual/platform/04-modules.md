# A4 · Modules and switchable functions

Applies to: main @ 1249f42, 26 Dec 2026  ·  Status: DRAFT for review (batch 1)

## The module table
_Status: derived from the code on main (`estate_ops/services.py`, Estate Settings JSON, hooks)._

| Key | What it does | Status | Default | Who can switch it | Depends on | What turns on and off with it | Data when switched off | Note / spec |
|---|---|---|---|---|---|---|---|---|
| core | Core estate operations: buildings, units, residents, issues, resident portal, Customer and invoicing | Live | on | Master (tenant type) | — | — | n/a: always on for an estate | — |
| `billing_enabled` | Monthly billing, suspension and reminders for residents (the estate's own charges) | Built, off by default | off | **Flexsource only** (a go-live gate like `notifications_enabled`; every change is written to the Master action log) | core, charges set in default charges | invoice job, suspensions, reminders | Kept; resumes from the next run, no back-billing | — |
| approvals | President approval of waivers, discounts, write-offs, refunds (thresholds; changes to levies always wait). **Loosening the rules (a higher limit, announcement approval switched off) also waits for the President**; tightening applies at once | Live | on (threshold 0 = every one waits) | Client Administrator (thresholds, subject to that rule) | billing | approval requests | Kept | — |
| announcements | Notices to residents with approval, audience, reminders, attachments, archive | Live | on; Estate Office notices need approval | Client Administrator (cost-bearing parts: Flexsource only) | core | notice pages, reminder job | Kept | — |
| message board tracking | Opened / acknowledged / response tracking per recipient | Coming | — | — | announcements | — | — | spec-rentals-module.md §17 (R4) |
| `service_access_codes` | Access codes, gate page, guard keys, gate sessions, check-in notices, access holds, QR | Live | estate on, rental off | Client Administrator, within what Master entitles | core | /gate, /my-estate/access-codes, CODE/SPECIAL commands, access-code charge | Kept; active codes expire after a confirmation naming how many | — |
| QR on codes (`send_code_qr_on_whatsapp`) | One picture (QR + code) per code; QR on the portal | Built, off by default | off | Client Administrator | access codes | code messages | Kept | — |
| guard key login (`guard_key_login_enabled`) | Guards sign in on /gate with a one-time key, not a password | Built, off by default | off | Client Administrator | access codes, WhatsApp | /gate sign-in | Kept | — |
| check-in notice (`notify_issuer_on_checkin`) | Tells the resident who issued a code when the guard confirms entry | Live | on | Client Administrator | access codes and WhatsApp set up for the estate. **Not held by the automatic-notifications gate**: it follows its own switch only | gate check-in messages | Kept | — |
| access hold (`enable_access_hold`) | Hold a unit's access-code service; optional pause of the access-code charge | Live | on | Client Administrator | access codes | hold actions, charge pause | Kept | — |
| `service_move_out` | Move-out workflow, exit form, optional landlord clearance, debt transfer, credit refund | Live | estate on, rental off | Client Administrator, within entitlement | core | move-out pages and requests | Kept | — |
| short-let (`enable_short_let`) | Declare a unit a short-let: guests not onboarded or monitored as residents | Built, off by default | off | Client Administrator | core | short-let declaration | Kept | — |
| landlord portal (`enable_landlord_portal`) | Owners see their units, bills and payments under My properties | Built, off by default | off | Client Administrator | core | landlord pages | Kept | — |
| change of ownership (`enable_ownership_change`) | Owner submits a change of ownership after the Administrator allows it on a unit | Built, off by default | off (window 90 days) | Client Administrator | landlord portal | ownership change requests | Kept (history kept) | — |
| `service_fines` | Infractions, evidence and fines | Live | estate on, rental off | Client Administrator, within entitlement | billing | infraction pages, Fine charge | Kept | — |
| LAWMA (`lawma_enabled`) | LAWMA invoices, reminders, defaulter lists | Live | **off for a newly provisioned client** (you switch it on per client); estates that existed before 26 Dec keep their setting | Flexsource only (permission level 1) | billing | LAWMA invoices, lists, Pay links | Kept | — |
| automatic notifications (`notifications_enabled`) | Go-live gate for every automatic notice on every channel; set after the data is verified; each change is logged | Built, off by default | off | **Flexsource only (permission level 2; the client can see it).** Per-notice-type switches stay with the Estate Administrator | — | all automatic messages | n/a | — |
| Paystack payments (`payment_mode`) | Pay buttons: Off, Demo (listed testers), Live; environment test or live | Live | Off | Flexsource only (permission level 1; the environment by registry) | a gateway account, a subaccount | Pay buttons, sessions, webhooks | Kept; sessions already issued still settle | — |
| Pay with Transfer | A one-time transfer account per payment (window `transfer_session_minutes`) | Live | with payments | Flexsource only | Paystack payments | transfer page | Kept | — |
| missed-payment checks (`reconcile_enabled`) | Asks Paystack about payments a missed webhook did not report | Live | on, every 10 min | Flexsource only (permission level 2) | Paystack payments | reconcile job | Kept | — |
| licence credit (Flow/Annual/Own) | Plans, monthly debit, sweep, statements, Tax Invoices, receipts, renewal invoices, pay links | Live | per signed licence | Flexsource only (licence) | hooks | /subscription-credit, jobs | n/a | — |
| WhatsApp | Message sending, templates, commands over WhatsApp | Built, off by default (sending needs Meta secrets; phase 2 branch not merged) | off | Flexsource only: sender number, phone number ID and every template name (level 2); the go-live gate above | Meta app secret, approved templates | all WhatsApp messages and commands | Kept | Q12 templates under review |
| entitlements | Signed per-tenant list of modules a tenant may use | Coming | tenant-type base set | Flexsource only | — | — | — | phase 5 (branch, not merged) |
| rentals (key `rentals`) | Properties, leases, rent schedule, reviews, quit notices, exit certificates | Coming | off | Flexsource only (Master flag) | entitlements, payee subaccounts | — | — | spec-rentals-module.md |
| ISP integration with NETAVO (key `isp_netavo`) | Links units to residents' internet services, shows each service's status, and places or releases the estate's own holds by rule or by hand, through the NETAVO API only (ESTAVO never switches internet on) | Coming | off | Flexsource only (Master-assigned) | entitlements (phase 5), a NETAVO sandbox; the registry will carry `features: [isp_netavo]` | — | — | spec-netavo-integration.md (design only; the NETAVO API is a draft) |
| console v1 / v2 | Read-only screens; actions including module switches and New client | Coming | — | Operators | — | — | — | spec-multitenancy.md phase 8 |

**Decisions (Gabriel, 25 Dec):**
1. Announcement settings are changed by the Estate Administrator (label corrected). Anything cost-bearing or tied to Flexsource's Meta account (WhatsApp sending, template names) is Flexsource-only.
2. `notifications_enabled` is Flexsource-only, a go-live gate after the data is verified; each change is written to the Master action log. Per-notice-type toggles stay with the Estate Administrator.
3. **Go-live blocker: entitlements (phase 5).** Without them a client Administrator can switch on any module within their tenant type (only `access_codes`, `fines` and `move_out` are in the code's `SERVICES` table; the other switches are plain Estate Settings fields). No paying client until phase 5 is merged.
4. WhatsApp stays *Built, off by default*; the messaging page is *Coming* until phase 2 is merged and the Meta secret is in.

## Enabling and disabling today
_Status: **Live**_

There is no `ops` command for module switches: they are fields of **Estate Settings** on the client's site, so the procedure is the same for the client's Estate Administrator and for you.

**Client-switchable** (Estate Administrator, or you through **Open**): Estate Settings → *Services & modules* (access codes, fines, move-out) and the `enable_*` fields of *Resident lifecycle*. **Flexsource-only** (permission level 1 or 2: payment mode, LAWMA, missed-payment checks, automatic notifications, the WhatsApp number and template names): sign in as an operator, **Open** the client from `/console`, then Estate Settings.

1. `/console` → **Open** next to the client (or the client's Administrator signs in).
2. Desk → Estate Settings → the client's estate.
3. Tick or untick the switch. Switching **Access codes** off asks you to confirm the number of active codes, which are then expired; nothing is deleted.
4. Save. The form's version history records who changed what; the notifications gate is also written to the Master action log.

**What you should see:** the module's pages, reports and menu entries appear or vanish; its scheduled jobs skip their work while it is off; nothing is billed for it.
**If it goes wrong:** switch it back. Switching on again resumes from the next run, with no back-billing.

## Enabling and disabling in console v2
_Status: **Coming** (console v2: module switches per client, operator only, logged)_

## What happens to data when a module is switched off
_Status: **Live**_

Nothing is deleted. Records stay but are hidden (permission hooks refuse, workspace links and portal pages go), its charge Items are not raised, its WhatsApp commands answer as unknown, its endpoints and jobs refuse or return. The only exception is active access codes, which are expired (after the confirmation above) when the access-codes service is switched off.

