# A4 · Modules and switchable functions

Applies to: main, 31 Dec 2026  ·  Status: DRAFT for review (batch 4)

## The module table
_Status: derived from the code on main (`estate_ops/services.py`, Estate Settings JSON, hooks)._

| Key | What it does | Status | Default | Who can switch it | Depends on | What turns on and off with it | Data when switched off | Note / spec |
|---|---|---|---|---|---|---|---|---|
| core | Core estate operations: buildings, units, residents, issues, resident portal, Customer and invoicing | Live | on | Master (tenant type) | — | — | n/a: always on for an estate | — |
| `billing_enabled` | Monthly billing, suspension and reminders for residents (the estate's own charges) | Built, off by default | off | **Flexsource only** (a go-live gate like `notifications_enabled`; every change is written to the Master action log) | core, charges set in default charges | invoice job, suspensions, reminders | Kept; resumes from the next run, no back-billing | — |
| approvals | President approval of waivers, discounts, write-offs, refunds (thresholds; changes to levies always wait). **Loosening the rules (a higher limit, announcement approval switched off) also waits for the President**; tightening applies at once | Live | on (threshold 0 = every one waits) | Client Administrator (thresholds, subject to that rule) | billing | approval requests | Kept | — |
| announcements | Notices to residents with approval, audience, reminders, attachments, archive | Live | on; Estate Office notices need approval | Client Administrator (cost-bearing parts: Flexsource only) | core | notice pages, reminder job | Kept | — |
| message board tracking | Delivered, opened and acknowledged, per recipient, with the Announcement Reach report (counts kept after archiving). Replies and responses, and open and acceptance tracking for rent notices, are not built | **Live** (opened and acknowledged); **Coming** (responses, rent notices) | on | n/a: part of announcements | announcements | Announcement Reach report | Kept | spec-rentals-module.md §17 (R4) for the rent-notice part |
| `service_access_codes` | Access codes, gate page, guard keys, gate sessions, check-in notices, access holds, QR | Live | estate on, rental off | Client Administrator, within what Master entitles | core | /gate, /my-estate/access-codes, CODE/SPECIAL commands, access-code charge | Kept; active codes expire after a confirmation naming how many | — |
| QR on codes (`send_code_qr_on_whatsapp`) | One picture (QR + code) per code; QR on the portal | Built, off by default | off | Client Administrator | access codes | code messages | Kept | — |
| guard key login (`guard_key_login_enabled`) | Guards sign in on /gate with a one-time key, not a password | Built, off by default | off | Client Administrator | access codes, WhatsApp | /gate sign-in | Kept | — |
| check-in notice (`notify_issuer_on_checkin`) | Tells the resident who issued a code when the guard confirms entry | Live | on | Client Administrator | access codes and WhatsApp set up for the estate. **Not held by the automatic-notifications gate**: it follows its own switch only | gate check-in messages | Kept | — |
| `access_code_income_treatment` | Whether the Access Code Service charge is the estate's income or **payable to Flexsource** (it decides whether money is owed to Flexsource). With its liability account, **Flexsource only**; every change is logged in the Master action log | Live | Estate income | **Flexsource only** | access codes | the account the charge is booked to | Kept | — |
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
| WhatsApp | Message sending, templates, commands over WhatsApp | Built, off by default (merged 26 Dec; sending needs the Meta secrets and `notifications_enabled`) | off | Flexsource only: sender number, phone number ID and every template name (level 2); the go-live gate above | Meta app secret, approved templates | all WhatsApp messages and commands | Kept | Q12 templates under review |
| entitlements (`ops/features.py`) | Signed per-tenant list of the features a tenant may use: `access_codes`, `garbage_collection`, `levies`, `fines`, `move_out`, `ownership_change`, `short_let`; an estate's own switch works only within it | Built (merged 26 Dec) | tenant-type base set (estate: all seven; rental: `levies`) | Flexsource only (Master, signed) | — | a feature that is not granted is off for the estate whatever its own switch says | Kept; granting again resumes | spec-multitenancy.md 8.3 |
| rentals (key `rentals`) | Properties, leases, rent schedule, reviews, quit notices, exit certificates | Coming | off | Flexsource only (Master flag) | entitlements, payee subaccounts | — | — | spec-rentals-module.md |
| ISP integration with NETAVO (key `isp_netavo`) | Links units to residents' internet services, shows each service's status, and places or releases the estate's own holds by rule or by hand, through the NETAVO API only (ESTAVO never switches internet on) | Coming | off | Flexsource only (Master-assigned) | entitlements (phase 5), a NETAVO sandbox; the registry will carry `features: [isp_netavo]` | — | — | spec-netavo-integration.md (design only; the NETAVO API is a draft) |
| console v1 / v2 | Read-only screens; actions including module switches and New client | Coming | — | Operators | — | — | — | spec-multitenancy.md phase 8 |

**Decisions (Gabriel, 25 Dec):**
1. Announcement settings are changed by the Estate Administrator (label corrected). Anything cost-bearing or tied to Flexsource's Meta account (WhatsApp sending, template names) is Flexsource-only.
2. `notifications_enabled` is Flexsource-only, a go-live gate after the data is verified; each change is written to the Master action log. Per-notice-type toggles stay with the Estate Administrator.
3. **Entitlements (phase 5) are merged (26 Dec)**, which clears the go-live blocker once they are deployed and each tenant has its signed list: a client Administrator can switch a service on only if you have granted it. A tenant with no valid list falls back to its tenant type's base set and Flexsource is alerted once.
4. WhatsApp (phase 2) is merged and stays *Built, off by default*: nothing is sent until the Meta secret is installed, a number is assigned to the tenant and Flexsource switches `notifications_enabled` on at go-live.

## Enabling and disabling today
_Status: **Live**_

**What you grant** (the entitlement list) is changed with `ops/features.py`; **what the estate switches on within it** is a field of **Estate Settings** on the client's site, the same for the client's Estate Administrator and for you.

```
ops/features.py list                          # every feature declared in this release
ops/features.py show <tenant>                 # what the registry records and what the site verifies
ops/features.py grant <tenant> <key>...      # add to the grants (a customer tenant needs --confirm --requested-by "<who asked>")
ops/features.py revoke <tenant> <key>...     # withdraw; the data is kept, granting again resumes
ops/features.py ensure <tenant>              # provisioning: a staging tenant gets its type's base set
```
Each change signs a complete new list through `ops/license.py` (the only code that opens the signing key), installs it on the site and logs it in `ops/tenants/<tenant>.yaml` under `entitlements:`: commit that.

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

## Entitlements from the console
_Status: **Live**_

Console > Actions > **Entitlements: show / grant or revoke**. Features are chosen from the release's own list, comma separated; a revoked feature's data is kept and granting it again resumes. For a real client you type `<client> grant` or `<client> revoke` first (A1).

## ISP integration (NETAVO)
_Status: **Release 1b built and tested against the frozen contract (mock); no estate is connected.** `ops/features.py grant isp_netavo` refuses until the 1b merge is made; after it, the entitlement can be granted._

**Who:** assigning is the Master's, connecting is Flexsource's. **Assign:** Console > Actions > Entitlements > grant `isp_netavo` (or `ops/features.py grant <client> isp_netavo`). **Connect:** `ops/tenant.py netavo-connect <client> --base-url https://... --client-id ... --secret-file <file> --mode sandbox` (the secret is read from a file you made, written to the site's configuration and never printed). **Webhook:** make NETAVO's subscription for `https://hooks.flexsourceltd.com/netavo/webhook/<id>`, then `ops/tenant.py netavo-webhook <client> --connection-id <id> --secret-file <file>` (the id goes in the client's registry file, which you then commit; the secret in estavo-hooks' own secrets, never printed); during a secret rotation run it again with the new secret (the old one is kept as `.previous` and accepted too) and `--end-overlap` when NETAVO's overlap is over. **Kill switch:** `ops/tenant.py netavo-pause <client> on|off`: no new holds, releases still go through; a lapsed licence or an empty credit has the same effect. The estate then switches on *ISP integration (NETAVO)* itself. Every call is in the *ISP Call Log* (append only, secrets removed). The daily job retries queued calls, reconciles holds with NETAVO and refreshes statuses; it sends no message. Webhooks, the rules engine and collection are later releases.
