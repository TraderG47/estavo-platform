# ESTAVO multi-tenancy: where we are (29 Dec 2026)

A handover summary for a new chat. Source of truth: `docs/spec-multitenancy.md` in TraderG47/estavo-platform (section 13 is the decision log; section 14 is the phase plan). Open questions for Gabriel: `~/estavo/QUESTIONS.md` on billing-main.

## State at 29 Dec (read this first; the older notes below are from 20 Dec)
- **The tracker is `QUESTIONS.md`** (open questions, then the Status table); **the decision log is `docs/spec-multitenancy.md` section 13** (newest entries first); **lessons that have bitten us are in `docs/known-pitfalls.md`: read it before each deploy**. The operations manual is `docs/manual/{platform,client}`; the end-to-end test Gabriel walks is `docs/acceptance-checklist.md`.
- **Merged and deployed:** everything through the rent module's R2b (renter registration, ID image retention, lease dispute, the staff buttons), the console v2 runner, the check account (automated checks never use Master links), and a clickthrough that opens record forms AND the guest pages (pay link, notice link, rent registration link, login, gate, wrong links) after each deploy.
- **Merged and deployed 29 Dec (tag phase-rent-r3-2026-12-29):** rent R3a (rent schedule), R3b (rent invoices), R3c (online rent to the building's payee, with an estavo-hooks change), R3d (late fees). Still in R3: rent fees on offline rent (month end, debited from the licence credit) and a receipts check. Then R4 (rent review), R5 (leaving, quit notices, exit certificate), R6 (reminders, vacancy, reports, portal roles), more console v2 slices, go-live, NETAVO release 1.
- **Merged and deployed 30 Dec (tag phase-rent-r4a-2026-12-29):** rent held for owners (report, Rent Handover with its journal, Q66 accepted), `ops/deploy.sh`, and R4a rent reviews (Rent Review record, notice PDF and e-mail, the renter's page `/rent-review/<token>`, the schedule follows binding reviews, history, renewal at the rent in force). Left in R4: the rest of the notice board generalisation (R4b: Accept/Decline for renewal offers, hand service for other notices). Rent fees on offline rent still wait for Gabriel's real percentage and per-unit minimum; a rental licence is already refused for a client until both are given.
- **Merged and deployed 30 Dec (tags phase-rent-r4b-2026-12-30, phase-notice-link-fix-2026-12-30):** R4b: a rent review binds on silence only when delivery is evidenced (opened, or served by hand or post with a scan), a late delivery moves the date, the setting *Silence after a delivered notice counts as acceptance* (default on), the unopened-notice alert with a fresh link, and the staff actions to record service and written acceptance. The demo notice link no longer expires.
- **Merged and deployed 30 Dec (tag phase-rent-r4c-2026-12-30):** R4c: the evidence of opening needs the renter to confirm (portal sign-in or an e-mailed code); a bare GET of a notice link records nothing (shared `notice_gate`); `check_stack` clears stale bodies and retries a no-answer once out loud (the 30 Dec rent-portal failure was a connection failure, not credentials).
- **Merged and deployed 30 Dec (tag phase-rent-r4d-2026-12-30):** R4d renewal offers (accept makes the renewal lease as a Draft; no acceptance by silence; lapse; unopened alert), the Announcement Reach report labels (opened may include scanners; acknowledged is the reliable figure), and `check_stack` writing each no-answer retry to `~/estavo-stack/check-stack-retries.log`. R4 is complete. Next: R5.
- **Merged and deployed 30 Dec (tag phase-rent-r5-2026-12-30):** R5a quit notices (period per frequency, the lease's own wins, warn not block, the confirmed-opening gate, no rent past the quit date, 30/7/1 reminders, holding over, the arrears alert), R5b move-out and the settlement statement, R5c the Certificate of Exit (blocked while money is owed by default) and its public page `/exit-check/<code>`. Next: R6.
- **Merged and deployed 31 Dec (tag phase-rent-r6-2026-12-31):** the R5 follow-ups (use and occupation, exit certificate approval) and R6: six rental reports plus a monthly occupancy snapshot, e-mail reminders (rent due, overdue, lease expiry) with owner copies, the owner statement (portal page, PDF, staff report) and the renter's My tenancy page. The rentals module is built apart from what waits on the Q12 WhatsApp templates and the real rent fee terms. Next in the queue: more console v2 slices, go-live preparation, NETAVO release 1.
- **Queue run, 31 Dec (tags phase-console-v2-2-2026-12-31, phase-netavo-r1-2026-12-31):** held rental messages (test-enforced), the owner statement's fee line, console v2 slice 2 (licence show/issue/renew, payment environment, WhatsApp number assign/release/transfer, entitlements, New client), manual batch 4 (B13 internet chapter, B8 brought up to date, platform chapters for the console), NETAVO release 1 (manual holds and status against the mock; no webhooks or rules yet; assigned to no client), fiscal years kept automatically, `docs/go-live-runbook.md` (rehearsed on a throwaway client with a restore drill), and `ops/rotate_logs.sh` (weekly cron). Decisions to review are Q67. Live Paystack is NOT approved (KYC first, then Gabriel's word naming the client).
- **Deploying:** `ops/deploy.sh` (in the repo, CI-tested; `--plan` lists the steps): build, sync, `up -d`, **`admin-up`**, migrate each staging site, reload map, check accounts, update `~/estavo-cron` to origin/main (fails the deploy if it does not land), seed service records, clickthrough, `check_stack`. Any failing step stops the deploy. About 25 minutes.
- **Worktrees:** `~/estavo-main` is always main (deploys run from it; never leave files in it during a deploy); `~/estavo-cron` is the detached checkout cron runs; `~/estavo-r1` is the current feature worktree; `~/estavo` is an old checkout on a stale branch and is not touched.

## Setup
- Host: billing-main (10.100.56.12), shared with production services that are never touched.
- Code: `~/estavo` = TraderG47/estavo-platform (main). One git worktree per phase: `~/estavo-1a`, `-1b`, `-3`, `-3d`, `-4`, `-5r`, `-6`, `-7`, `-2`, `-5`, `-3a`.
- Stack: `~/estavo-stack`, compose project `estavo`. All services run `estavo-platform:main` (`:dev` is the rollback). HTTP is on 8042; estavo-hooks' public listener is on 8043 behind NPM (`ESTAVO_NPM_ADDRESS=100.67.133.46`), at `https://hooks.flexsourceltd.com`.
- Staging sites: demo-estate (estate) and rent-portal (rental).
- Stack: Frappe v16 / ERPNext v16, Python 3.14.
- Working mode:
  - Phases run in order: 1 → 1a → 1b → 3 → 3b → (rentals R1–R6 if approved) → 4 → 5r → 6 → 7 → go-live, then 2 → 5 → 3a.
  - Each phase lives on its own feature branch, and each branch contains the previous one.
  - When a phase's full test suite passes, its branch merges into main with `--no-ff`, gets the tag `phase-<n>-<date>`, and main and the tag are pushed.
  - No customer-specific code: every feature is generic, per tenant, enabled by the Master, and off by default.
- There is no phase "1c". The phases after 1b are 3, 3a, 4, 5r, 6, 7, 2 and 5.

## Status by phase

| Phase | What it is | Status |
|---|---|---|
| 1 | Registry and provisioning, the estavo stack, two staging sites | **Merged**, tag `phase-1-2026-12-18`, deployed |
| 1a | Licensing (spec 9.1–9.2) | **Merged**, tag `phase-1a-2026-12-18` |
| 1b | Accounts, roles, approvals (spec 10) | **Merged**, tag `phase-1b-2026-12-19`; follow-up (approval-rule tests, CI fixes, deadlock retry) merged 19 Dec after a fully green CI run |
| 3 | Payments: Paystack only, split at collection, estavo-hooks | **Merged**, tag `phase-3-2026-12-19`; hooks deployed on 8043 |
| 3d | Decision 5 (DVAs at cut-off) and decision 4 (Cloudflare) | **Merged** 19 Dec |
| 3b | Test Paystack button, test payments without a subaccount (KYC pending), test/live fully separated | All three steps coded on `feature/phase3b-paystack-test`; main merged in; CI on `ci/phase3b-paystack-test`; **report to Gabriel before merging** |
| 1b-2fa | Administrator/Master password login is a login as nobody (no 2FA leak) | `feature/phase1b-admin-login-2fa`, main merged in, CI on `ci/…`; then merge, redeploy and rerun `check_stack` |
| R | Rentals module | Spec on main; plan on `feature/docs-rentals-plan`; waiting on Gabriel (Q21–Q25) |
| 4 | Generic release (remove fork-specific bits, per-site branding) | Coded; full suite pending |
| 5r | Rental defaults (`service_enabled`) | Coded; full suite pending |
| 6 | Per-site backups and operations | Coded; backups now use age; full suite pending |
| 7 | Staging tenants (demo estate and rental) | Coded; full suite pending |
| 2 | WhatsApp per tenant on estavo-hooks | Coded, with global number uniqueness and the template draft; full suite pending |
| 5 | Switches, features, entitlements | Coded; full suite pending |
| 3a | Technology Service Fee (9.3) | Coded; full suite pending |
| 8 | estavo-master console | Not scheduled |

The full local suite (about 1,290 tests) takes about 2 hours and runs one at a time, because the branches share one test site. GitHub Actions runs the same suite in about 13–16 minutes.

## What changed, by phase

### 1: registry and provisioning (merged)
- `ops/tenants/*.yaml` registry with checks, including prefix rules.
- The estavo stack with Host routing, and a 404 for unknown hosts.
- `provision_tenant.sh`, and the two staging sites.
- CI guard: the image publishes only to ghcr.io/traderg47/estavo-platform.

### 1a: licensing (merged)
- Signed licences, managed with `ops/license.py`. The signing key is in `~/.config/estavo/licence/`, and only that script opens it.
- Verification. A missing or invalid licence raises an alert and starts grace.
- Demo banner and warnings, the payment cut-off, a grace of 1–4 weeks, then hold.
- During hold:
  - payment webhooks are only recorded;
  - the gate falls back to manual verification;
  - the scheduler and notices are guarded.
- Manual Gate Entry is a read-only audit record.

### 1b: roles and approvals (merged, follow-up merged 19 Dec)
- The estate role set: Estate President, Estate Administrator, Estate Office, Finance Office, Auditor, Security Gate, Landlord and Resident. Every old role was mapped and then removed.
- Master user and role:
  - signed one-time Master links;
  - impersonation;
  - the Master Action Log;
  - `ops/master.py`.
  - The Master signing key is `~/.config/estavo/master/master-2026-1.key`. Back up only that file, offline.
- President approvals with per-estate thresholds. **Rule confirmed by Gabriel:** only these wait for the President:
  - charge or levy definitions: amounts, new levies, removed levies;
  - waivers and discounts, write-offs, and refunds above the threshold.
- No approval for:
  - a new unit's first charge rows (onboarding set-up);
  - assigning or moving a unit between existing charge schedules;
  - occupant changes: move-in, move-out, household and staff.
- There are tests for each case, and the rule is in the decision log.
- Follow-up on the branch, not yet on main:
  - those tests;
  - a real Levy Run in the levy test;
  - a webhook processed twice at once that deadlocks in the database is now retried, up to 3 tries, with a test;
  - CI repairs (below).

### 3: payments with Paystack (fixing, suite rerunning)
- **estavo-hooks**:
  - a public, webhook-only listener with the Paystack IP allowlist and signature check;
  - an internal API on the Docker network;
  - forwarding by prefix and by DVA;
  - the platform ledger.
- One Paystack subaccount per tenant, created with `ops/tenant.py paystack-subaccount`. Payments are initialised with the subaccount and `transaction_charge`, and both shares are recorded from `fees_split`.
- The prefix locks after the first payment. There's a per-estate Collections and Fees report.
- All Squad code was deleted.
- The Paystack **test** key is stored on the server. Gabriel did it; it never passed through chat.
- Hooks will listen on **port 8043 (final)**:
  - public name `hooks.flexsourceltd.com`, through Gabriel's NPM;
  - Paystack webhook URL: `https://hooks.flexsourceltd.com/paystack/webhook`.
- Fixed 19 Dec, after the first full run (21 payment failures):
  - **Bug:** on a new gateway account, a fee value of 0 (no flat fee, no waiver) was replaced by Paystack's ₦100 flat fee and ₦2,500 waiver. A 0 is now kept, and the form opens with Paystack's schedule as defaults.
  - The tests were moved to the Paystack design:
    - the webhook answers "queued" and processes afterwards;
    - amounts follow Paystack's model, with the total rounded up to the naira (₦10,000 net is ₦10,109);
    - a confirmed failed charge leaves the session open (MISMATCH) and posts nothing;
    - the licence-hold test checks the new webhook path.

### 3d: decision 5 (branch)
- When a tenant passes the licence payment cut-off, its Paystack dedicated accounts are deactivated, and they're reactivated on renewal.
- If Paystack returns a new account number, it replaces the old one.
- Checked hourly by hooks; the CLI command is `dva-sync`.
- This still needs confirming against Paystack's test mode.

### 4: generic release
- Fork-specific content deleted.
- Per-site branding with neutral ESTAVO defaults, and a per-site manifest.
- Links built from the site's URL.
- Wording and the WhatsApp number come from settings.

### 5r: rental defaults
- The `service_enabled` framework.
- Rental tenants have access codes, gates, fines and move-out hidden; their endpoints refuse and their jobs skip.

### 6: backups and operations
- Per-site backups, **now encrypted with age to one Flexsource public key**. The private key stays on Gabriel's Mac, never on the server.
- Per-tenant R2 prefixes are kept.
- The server checks integrity; the full restore test runs on the Mac.
- The nightly cron job (01:30) is approved, and is installed once phase 6 is on main and the public key is set.

### 7: staging tenants
- A seeded demo estate with no real residents, and the rental tenant.

### 2: WhatsApp per tenant
- One number per estate, routed by `phone_number_id`.
- **Global number uniqueness (Gabriel, 19 Dec):**
  - both the `phone_number_id` and the E.164 number are unique across all tenants and hosts;
  - this is enforced in registry validation and CI, in `ops/tenant.py`, and at runtime in hooks (refuse to route, and alert).
- Numbers change hands only through `whatsapp-assign`, `whatsapp-release` and `whatsapp-transfer <from> <to>`. Each logs who, when and why, in both registry files.
- Released numbers are kept in a history, and reusing one needs `--confirm`.
- demo-estate's number is +2347070000939. The plan is to transfer it to the first customer.
- Template set draft: `docs/whatsapp-template-set.md`, 30 `estavo_*` templates, not submitted to Meta. It has 6 review points for Gabriel.

### 5: switches and entitlements
- Signed entitlements and `ops/features.py`, with per-estate switches within the entitlements.
- Short-let and change of ownership are entitled but **off by default** on new estates.

### 3a: Technology Service Fee
- A fee line, fee-first allocation, the fee as `transaction_charge`, and offline fees with a monthly statement.

## CI (GitHub Actions)
- Actions is enabled. The early runs failed on setup, not code:
  - wkhtmltopdf now comes from upstream, pinned by checksum;
  - the missing site folders are created;
  - the `apps.txt` newline is fixed;
  - emails are muted, there's an empty asset map, and Chromium is configured.
- A failed run now writes readable annotations: the failing modules, the distinct causes and the last stack frames. You don't need to sign in to read them.
- **Triggers (Gabriel, 19 Dec; merged 4c62b97)**: pull requests, pushes to main and to `ci/**`, and Run workflow. Feature branches run on request: `git push origin feature/x:ci/x` (a commit not pushed before). `docs/**` and `*.md` skip the run. A newer push to the same ref cancels the older run.
- The test site is set up (`complete_setup`) and migrated before the tests, so the after_migrate hooks run; this fixed the order-dependent `test_n22` failures on main.
- The CI files were copied to branches 2, 3a, 4, 5, 5r, 6 and 7 (age install kept on 2, 3a, 5, 6, 7). Branches 2, 3a and 5 conflict with main in hooks `app.py`; resolve that when each is next.

## State (20 Dec evening)
Merged and deployed: 1, 1a, 1b (+ login fix), 3, 3b, 3c (Pay with Transfer on our page), 3e (safeguards), A (admin channel, rules OFF), S (single sign-on; console site `master.admin.flexsource.internal` on the bench), 4 + 5r + 6 (tag phase-6-2026-12-21; backup cron installed) and 7 (tag phase-7-2026-12-21; demo data loaded on both staging sites). Main = 4133c2d + docs; CI green. The licence wallet (spec-licence-wallet.md, three plans) replaced 9.5 and 3a: plan in docs/plan-licence-wallet-3w.md, nothing built. Both staging sites run the latest image; `ops/check_stack.sh` passes.
- Admin channel: built, tested end to end on loopback, switched off: `ops/stack.sh admin-enforce on` after Gabriel does the firewall, resolver, CA and certificate steps (`docs/admin-channel.md`). The admin frontend (`frontend-admin`, profile `admin`) is not running; ESTAVO_ADMIN_BIND is blank in the stack's .env.
- Licensing models A/B/C (spec 9.5) and the Q38 mechanism (per-payment split group, all-proportional, for model B) are specified; 3a (revised, 9-11 d) implements them later.
- Open questions for Gabriel: Q39-Q44 and the rentals questions, in QUESTIONS.md.

## Deploy routine (every time main changes)
1. `ops/build_image.sh main` (from `~/estavo` on main). 2. `ops/stack.sh sync` (**regenerates `~/estavo-stack/generated/tenants` and the site map; hooks reads its registry from there, not from the image**: forgetting it left demo-estate without `allow_no_subaccount` on 20 Dec). 3. `ops/stack.sh up -d`. 4. `bench --site <site> migrate` on each staging site AND on the console site `master.admin.flexsource.internal`. 5. `ops/check_stack.sh`. 6. **`git -C ~/estavo-cron fetch -q origin && git -C ~/estavo-cron checkout -q --detach origin/main`**: the 01:30 backup cron (`ops/backup.py run --all`, installed 21 Dec, log `~/estavo-stack/backups/cron.log`) runs from that fixed checkout, never from `~/estavo`, which switches branches. Local retention: the newest 14 per tenant. The console site is not in the registry, so it is not backed up yet.

## State (24 Dec)
Merged and deployed: 3w-1 milestones 1-7a (units and credit ledger, sweep, monthly jobs, credit driving grace/hold, card top-up and `/subscription-credit`) and the mail fixes (Google Workspace SMTP, three senders, display names, Reply-To the estate office, no "Sent via ERPNext" footer; SPF, DKIM and DMARC pass). On `feature/phase3w-1-statements` (in CI, merges when green): 7b monthly statements and Tax Invoices (FLX-<year>-<serial>), VAT as dated platform settings (`ops/tenant.py platform-settings|platform-setting`; **Tax Invoices are held until Gabriel sets `flexsource_tax_id`**), receipts for top-ups (RCT-...), milestone 8 (Annual renewal and Own maintenance invoices, `invoice-paid`) and the simulated-quarter integration test. Rent module (renamed from Rentals): spec section 17 and the plan update are on main (27-37 d; Q57 NIN provider still open).

## State (26 Dec)
Merged and deployed (main `1249f42`, tag `phase-settings-gates-2026-12-25`): the Flexsource-only settings gates (notifications gate logged, WhatsApp sender and template names), `ops/tenant.py wallet|wallet-credit|wallet-debit`, no "Powered by" footer, the admin-certificate check (daily cron 06:15), the onboarding document (dry-run on a throwaway tenant, now removed, with its five gaps fixed), and manual batch 1. Backups: the hooks ledger is in the nightly job and R2; the backup age private key is no longer on billing-main; the licence and Master key backup is done and test-decrypted. **Open branches:** `feature/batch1-review` (Gabriel's 8 review points: licence issue refuses unset or zero prices for a real client, LAWMA off for newly provisioned estates, hosts-file/Tailscale/retention/key-copy/gate-on-hold wording), `feature/console-v1` (read-only operator screens `/console`, `/console/client`, `/console/platform` through the console's own read-only credential to hooks; `ops/console.py hooks-credential`), `docs/manual-batch2` (A5, B1, B2, B9) and `docs/manual-batch3` (the rest of the manual; A12 generated), the last two waiting for Gabriel's review. Housekeeping done 26 Dec (images, rental kit archive (test-decrypted by Gabriel on his Mac: verified), scratch files; build-cache prune of entries older than 7 days).

## Next steps on resume
Merge `feature/batch1-review` then `feature/console-v1` when CI is green; deploy (the console needs `ops/console.py hooks-credential` once, then the hooks image); Gabriel reviews manual batches 2 and 3; then restore commands and the Scenario B drill (go-live blocker), merge phases 5 (go-live blocker) and 2, 3w-2 with console v2, the Rent module R1-R6, go-live.

## Waiting on Gabriel
1. Age backup test-decrypt result (then OK to delete the old per-tenant keys and the 18 Dec `.enc` backup).
2. Q57 (NIN verification provider), Q50 (accountant: VAT on receipt of prepayment or on charge; the build assumes on charge), Q44, Q12, Q9, Q8; the tax number (`flexsource_tax_id`).
3. Paystack KYC; R2 credentials; Meta app secret; WhatsApp template review (Q12).
4. Public DNS/NPM for demo-estate (no record) and rent-portal (Cloudflare 525: no NPM host/cert).
- **Review of the queue run, 31 Dec (merged and deployed, tag phase-netavo-r1b-2026-12-31):** Q67 accepted; NETAVO release 1b (webhooks through estavo-hooks, resident notices, terminate as an Approval Request, `ops/features.py` refuses the grant until the merge), the balance message at first switch-on, `check_stack` warns on uncommitted registry files, the old worktrees and branches archived as `archive/<branch>-2026-12-31` and removed. See Q68.
