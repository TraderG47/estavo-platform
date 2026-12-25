# ESTAVO Operations Manual — specification

**Owner:** Gabriel Adeyemo (Flexsource Solutions Limited)
**Status:** spec v1, 25 Dec 2026. Claude Code writes the manual from the code; Gabriel reviews.
**Where it lives:** `docs/manual/` in estavo-platform. It is versioned with the code, so the manual always matches the release it ships with.

Two books:
- **Book A, the Platform Manual,** is for Flexsource operators: the Master and console, tenants, licences, modules, billing, payments, backups.
- **Book B, the Client Manual,** is for an estate's or rental business's own staff: President, Finance Office, Estate Manager, Accountant, Security.

Book B must never mention anything that only Flexsource can see or do: Master, licence signing, other tenants, the hooks ledger, the admin channel.

---

## 1. Rules for writing it

1. **Only what is built.** Every feature is marked with one of:
   - **Live**: merged and deployed;
   - **Built, off by default**: merged, enabled per tenant;
   - **Coming**: planned, not merged. Coming features get one line and a pointer to the spec, nothing more.
2. **Every command is checked.** Each `ops/…` command is run with `--help` (or `--dry-run`) on billing-main, and its usage is copied from that output. Nothing comes from memory or from a spec.
3. **Every setting comes from the code.** Field names, labels, defaults, who may change them (role), and whether the change is logged come from the DocType JSON and the permission code.
4. **No secrets, ever.** Show file paths and key *names*, never values. Steps that print a credential say: "run this in your own SSH session".
5. **Customer wording.** Book B says "prepaid subscription credit" or "licence credit", never "wallet". Client-facing names are ESTAVO Flow, Annual and Own.
6. **Each procedure follows one pattern:** *When to do this* → *Who can do it* → *Steps* (numbered, one action each) → *What you should see* → *If it goes wrong*.
7. **Screenshots:** placeholders such as `![ ](img/<book>-<section>-<n>.png)` with a one-line caption describing what the shot should show. Gabriel or Claude Code captures them on staging later.
8. **Version line** at the top of every file: `Applies to: main @ <short-sha>, <date>`.

## 2. Book A — Platform Manual (`docs/manual/platform/`)

| # | File | Must cover |
|---|---|---|
| A0 | `00-overview.md` | What ESTAVO is. The architecture: one bench, one site per tenant, estavo-hooks, the console site. Ports 8042/8043/8044. Ingress: Cloudflare → NPM → Tailscale → billing-main. The admin channel. A diagram. Glossary. |
| A1 | `01-access.md` | Admin channel: hosts entries, the self-signed wildcard cert (fingerprint check, renewal), `admin-up`, `admin-enforce`. Operator login with 2FA (`operator-2fa`, `operator-reset-link`). Console. SSO "Open" into a tenant. Break-glass Master links (`ops/master.py link`), with when it's allowed and the alert it raises. Adding or removing an operator. Lost 2FA device. |
| A2 | `02-tenants.md` | Tenant lifecycle: registry file (every field, with a template), provisioning, domains (Cloudflare DNS, NPM proxy host, add-domain, admin hosts line), staff users, data import (units, residents) with templates, welcome mail. Suspend, hold, resume. Deprovisioning (never automatic; backup and Gabriel's OK). Links to `onboarding-new-client.md`. |
| A3 | `03-licences.md` | Plans: Flow, Annual, Own, with every licence field and its default. Issuing a licence (`ops/license.py`), including the client approval record it requires. Licensed units vs billable units and the true-up. Renewal: manual, `renew-paid`, `licence_auto_renew`. Grace and hold, and what's blocked during hold. Where the signing key lives, its backup (`backup-keys`), and what happens if it's lost. Verifying a licence. |
| A4 | `04-modules.md` | **Every module and switchable function, in one table:** key, what it does, status (Live / Built-off / Coming), default, who can switch it (Master only vs client admin), dependencies, what turns on and off with it, and whether existing data is kept when it's switched off. Then the exact steps to enable and disable, both today (command) and in console v2. Must include at least: core estate ops, billing and charges, approvals, announcements and message board, gate access and QR, check-in notice, move-in/out, short-let, change of ownership, Paystack payments, Pay with Transfer, WhatsApp, rentals, plus any others the code has. |
| A5 | `05-billing-credit.md` | Licence credit: the ledger, the monthly cycle (1st debit, 20th top-up request, grace, hold), the sweep (formula, cap, target), top-ups, statements, Tax Invoices (`FLX-`), receipts (`RCT-`), Annual and Own invoices with pay links and reminders. VAT platform settings (`platform-setting`, `platform-settings`) and the TIN. `platform-ledger`. WhatsApp metering. Manual credit and debit adjustments, with who may make them and the audit trail. |
| A6 | `06-payments.md` | Paystack test vs live, keys (file names only), webhooks (`/paystack/webhook/test`, `/live`), subaccounts (create, refresh, set, disable), split groups, Pay with Transfer, the safeguards (3e), unrouted payments and `retry-forwards`, reconciliation. Refunds: state the current rule and that Q8 is still open. |
| A7 | `07-messaging.md` | Email: the Google Workspace setup, the three sender roles, display names, Reply-To rules, the footer setting, and testing deliverability (header check). WhatsApp per tenant: secrets, `ops/tenant.py whatsapp`, webhook, templates. Hold-mode rules for notices. |
| A8 | `08-backups.md` | The nightly job, what's included (sites, console, hooks ledger), R2, retention, the age key and its three copies, the test-decrypt. Links to `runbook-data-recovery.md` for restores. |
| A9 | `09-monitoring.md` | Alerts (`alerts`, `history`, `status`, `unrouted`): every alert type, what it means and what to do. The cron jobs (backup, renew-paid, monthly jobs) and their logs. A daily and weekly operator checklist. |
| A10 | `10-releases.md` | Branches, CI, merge rules, deploying, migrations, the stack check, rollback, the staging sites. What Claude Code may and may not touch on billing-main. |
| A11 | `11-security.md` | Where every secret lives and how it's created (umask, nano, chmod 600). Never-print rules. Key inventory: age key, licence signing key, Master link keys, admin TLS key, R2 key, SMTP app password, Paystack keys. Rotation steps for each. What to do on suspected compromise. NDPA notes. |
| A12 | `12-command-reference.md` | **Generated:** every `ops/*.py` and `ops/stack.sh` subcommand with its `--help` output, grouped by tool. Include a script `tools/gen_command_reference.py` so it can be regenerated each release. |

## 3. Book B — Client Manual (`docs/manual/client/`)

| # | File | Must cover |
|---|---|---|
| B0 | `00-welcome.md` | What ESTAVO does for the estate. Signing in. Roles at a glance. Getting help: support address, what Flexsource does vs the estate. |
| B1 | `01-roles.md` | Every role: what it can see and do. Approvals: what needs the President's approval, thresholds, and how approving works. Adding and removing staff. |
| B2 | `02-settings.md` | **Estate Settings, every field the client may change:** label, meaning, default, effect, and who may change it. Office email (used as Reply-To), letterhead and logo, notice periods, invoice and reminder schedules, late fees, guarantor and owner-approval switches (rentals). Fields only Flexsource can change are listed as "set by Flexsource". |
| B3 | `03-properties-residents.md` | Buildings, units, owners, occupants. The resident lifecycle: adapt the existing staff guide (`staff-guide-resident-lifecycle.md`), removing anything specific to Kingsbay. Move-in and move-out. |
| B4 | `04-charges-invoices.md` | Charges and levies, schedules, invoices, part payments, waivers, discounts, write-offs, refunds (with approvals), statements to residents. |
| B5 | `05-payments.md` | How residents pay (card, Pay with Transfer), what staff see, manual receipts, matching unrouted payments, receipts. |
| B6 | `06-communication.md` | Message board and announcements: tracking opened, acknowledged and responses; email; WhatsApp when enabled. |
| B7 | `07-access-security.md` | Gate access, QR codes, visitors, check-in notices. |
| B8 | `08-rentals.md` | Only if enabled: properties, leases, tenant registration and NIN, rent schedule, receipts, reviews, quit notices, exit certificate. Mark each part with its status. |
| B9 | `09-subscription.md` | The `/subscription-credit` page: balance, statements, Tax Invoices, receipts, topping up, what happens at low balance, grace and hold (in plain words), renewals for Annual and Own. |
| B10 | `10-reports.md` | Every report, what it shows, and who can run it. |
| B11 | `11-resident-guide.md` | A short guide staff can share with residents: signing in, paying, the message board, QR access. |
| B12 | `12-faq-troubleshooting.md` | Common problems and fixes. |

## 4. Delivery

1. **Outline first.** Create every file with its headings and status markers filled in, and report the module table (A4) and the settings inventory (B2) for Gabriel's review. **Stop there.**
2. **Then write it, in this order:** A4 → A1 → A2 → A3 → A5 → B2 → B1 → B9 → the rest.
3. **Check it:** every command in Book A is run with `--help` or `--dry-run`. Run one procedure from A2 (the onboarding dry run) and one from A1 (adding an operator) exactly as written.
4. **Keep it current:** every future phase that changes a setting, command or module updates the manual in the same pull request. CI flags a new `ops` subcommand that is missing from A12.
5. When Book B is final, Flexsource will publish it to clients as a formatted document or PDF.
