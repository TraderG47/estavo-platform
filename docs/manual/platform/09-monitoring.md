# A9 · Monitoring and routine checks

Applies to: main, 31 Dec 2026  ·  Status: DRAFT for review (batch 4)

## Alerts: every type, what it means, what to do
_Status: **Live**_

List them with the hooks CLI line in A6 (`status` shows the count and each tenant's state; `alerts` lists the open ones) or `ops/tenant.py payment-alerts`; close one with `ops/tenant.py payment-alerts --ack N --note "what you did"`. The same alerts show on `/console/platform` and per client on `/console/client`.

| Alert | What it means | What to do |
|---|---|---|
| `payment mismatch` | A payment arrived whose subaccount, environment or amount does not match what is on record: it was **recorded but not posted**. Also raised when a top-up or an invoice is paid for a different amount than asked (not credited, not settled) | Open the detail (tenant, reference). Check the payment in Paystack against the estate's subaccount (A6). Fix the configuration or ask the payer; then acknowledge with a note |
| `sweep skipped` | The split group for a payment was refused by Paystack, so the payment went ahead **without Flexsource's share** | The client's payment is safe. The credit will catch up on later payments; check Paystack's message in the detail, and acknowledge |
| **Nightly backup needs attention** (an e-mail from `alerts@`, not a console alert) | Last night's run had a backup that **failed**, or was made but **not uploaded** (`uploaded: False`): no safe copy off the server for that night | Read `~/estavo-stack/backups/cron.log` for the named backup; fix the cause (R2 credentials in `rclone.conf`, `ESTAVO_R2_BUCKET` in `.env`, disk space), then run `ops/backup.py run <name>` by hand and check `uploaded: True` |
| `wa_rate_missing` | A month's WhatsApp usage cannot be priced because a category has no US-dollar rate, or a day has no `usd_ngn_rate`: the month's charge is **held back** | Set the missing value with `ops/tenant.py platform-setting wa_rate_<category> <usd>` or `usd_ngn_rate <naira>` (A5); the charge is made on the next job run; acknowledge the alert |
| `invoice_held` | A Tax Invoice (or an Annual/Own invoice) cannot be issued because **Flexsource's tax number is not set** | `ops/tenant.py platform-setting flexsource_tax_id <number> --reason "…"` (A5); the invoice is issued on the next job run |

Other things that reach you by e-mail from `alerts@`: a **nightly backup that failed or was not uploaded**, (to the address in the platform settings): a **renewal made by `renew-paid`** (client, plan, old and new term) and a **renew-paid failure** (once per cause), and the **admin certificate** 30 days before it expires. A site that loses its licence logs an error on that site (A3). Alerts for the WhatsApp number or Meta webhook arrive with the WhatsApp phase (**Coming**).

## The cron jobs and their logs (backup, renew-paid, monthly jobs, certificate check)
_Status: **Live**_

| When | What | Log |
|---|---|---|
| 01:30 daily | `ops/backup.py run --all` (A8) | `~/estavo-stack/backups/cron.log`, `backup-log.jsonl` |
| Hourly, at :05 | `ops/license.py renew-paid` (A3): renews a client whose invoice was paid, only if `licence_auto_renew: true` | `~/estavo-stack/backups/renew-paid.log` |
| 06:15 daily | `ops/admin_cert.py check` (A1): e-mails alerts@ once, 30 days before the admin certificate expires | `~/estavo-stack/backups/admin-cert.log` |
| 1st of the month, from 00:30 (Africa/Lagos) | **Monthly credit jobs, inside estavo-hooks** (not cron): subscriptions, true-ups, statements and Tax Invoices; the 20th: top-up requests (A5) | the hooks container log: `ops/stack.sh logs --tail 100 hooks` |

All cron lines run from `~/estavo-cron`. If a job stops running after a deploy, check that checkout is current. `run-jobs` (hooks CLI line in A6) runs the monthly jobs now if one was missed; they are safe to repeat.

## Daily operator checklist
1. `ops/check_stack.sh`: every line `ok`, ends `ALL CHECKS PASSED`. It signs in with each staging tenant's check account (A1), so a run sends **no** break-glass e-mail: the only "Master link used" mails you receive are ones a person caused, and each of those is worth reading.
2. Yesterday's backup: `tail -3 ~/estavo-stack/backups/cron.log`: every set `uploaded: True`.
3. Open alerts: `ops/tenant.py payment-alerts` (none, or each one understood).
4. If something was deployed: `git -C ~/estavo-cron log --oneline -1` matches `main`.

## Weekly operator checklist
1. `ops/license.py digest`: licences expiring, on hold or missing.
2. Clients with a negative credit (`/console`: Credit column), and which ones got a top-up request.
3. `/console/platform`: VAT settings and the tax number are what they should be; no `invoice_held`.
4. Disk: `df -h /` and Docker's reclaimable space (`docker system df`, read-only) before it matters.
5. Once a month: the `RCT-`/`FLX-` documents of the month just closed are listed for each client (`ops/tenant.py statements`), and the platform's books look right (`ops/tenant.py platform-ledger YYYY-MM`).
6. Once a quarter: test-decrypt a backup on the Mac (A8).

## Log rotation
_Status: **Live** once the weekly cron line is installed (A10)_

`ops/rotate_logs.sh` (weekly, Sunday 03:10, from `~/estavo-cron`) rotates `run/runner.log`, `check-stack-retries.log`, `backups/cron.log`, `backups/renew-paid.log` and `backups/admin-cert.log`: **14 weekly rotations, compressed, so at least 90 days are kept**. `master-actions.jsonl` is the audit trail and is **never deleted or truncated**: it is rotated only when it passes 100 MB, by renaming it to a compressed, dated copy (a new file takes its place at once), and every copy is kept for ever. `ops/rotate_logs.sh --dry-run` shows what it would do; `--force` rotates now. Backups (`*.tar.age`, `*.sha256`), the licence copies and everything under `secrets/` are not touched by it.
