# A3 · Licences

Applies to: main, 31 Dec 2026  ·  Status: DRAFT for review (batch 4)

A licence is a signed document stored in the client's `site_config.json` and logged in its registry file. Only `ops/license.py` signs one. Plans: **Flow** (prepaid licence credit, no expiry), **Annual** (a 12 or 24 month term), **Own** (perpetual with yearly maintenance). The signed values below are the plan's terms; the defaults apply unless you set a term.

## Plans and every term with its default
_Status: **Live**_

| Plan | Term | Allowed | Default |
|---|---|---|---|
| flow | `billing_basis` | per_unit, percent_of_rent, flat | per_unit |
| flow | `unit_price` | 0–10000000 | 1000 |
| flow | `billable_unit_rule` | occupied_with_floor, all_declared | occupied_with_floor |
| flow | `minimum_monthly_charge` | 0–100000000 | 0 |
| flow | `rent_fee_percent` | 0–100 | 0 |
| flow | `rent_fee_minimum_per_unit` | 0–10000000 | 0 |
| flow | `flat_monthly_charge` | 0–1000000000 | 0 |
| flow | `onboarding_fee` | 0–1000000000 | 0 |
| flow | `prepay_months_at_onboarding` | 0–12 | 2 |
| flow | `sweep_cap_percent` | 0–10 | 3 |
| flow | `wallet_target_months` | 1–3 | 1 |
| flow | `wallet_buffer` | 0–1000000000 | 0 |
| flow | `annual_prepay_discount_percent` | 0–50 | 10 |
| flow | `whatsapp_allowance_per_month` | 0–1000000 | 0 |
| annual | `term_months` | 12, 24 | 12 |
| annual | `annual_price` | 0–10000000000 | 0 |
| annual | `prepay_discount_percent` | 0–50 | 10 |
| annual | `renewal_invoice_days` | 1–120 | 30 |
| annual | `whatsapp_allowance_per_month` | 0–1000000 | 500 |
| perpetual | `licence_fee` | 0–10000000000 | 500000 |
| perpetual | `annual_maintenance` | 0–10000000000 | 250000 |
| perpetual | `maintenance_paid_until` | date | None |
| perpetual | `whatsapp_allowance_per_month` | 0–1000000 | 0 |

**Two things the table does not show.** (1) `prepay_discount_percent` (Annual) is **10 for a 12-month term and 15 for a 24-month term**: `ops/license.py issue` sets it when it signs the licence, unless you give `--term prepay_discount_percent=N`; the 10 in the table is only the starting value, and the signed licence carries one number. (2) `annual_prepay_discount_percent` (Flow) is declared in the licence but **no billing uses it today**; leave it at its default.

Terms every plan carries (defaults): `overage_unit_price` 1000, `whatsapp_margin_percent` 20, `wallet_grace_days` 7, `topup_fee_bearer` `client`. `vat_percent` is no longer used: VAT comes from the platform settings (A5). Every price is a placeholder until you set it for the client with `--term NAME=VALUE`, and **`ops/license.py issue` refuses a real client's licence unless every price term of the plan is given explicitly with `--term`** (the built-in and platform defaults do not count) and is above zero: Flow `unit_price` (per-unit), `flat_monthly_charge` (flat) or `rent_fee_percent` plus `rent_fee_minimum_per_unit` (percent of rent; the minimum may be an explicit 0); Annual `annual_price`; Own `licence_fee` and `annual_maintenance`. Staging tenants may use the defaults. Also signed with the licence: `licensed_units` (the number agreed with the client: a minimum, never a ceiling), the start, the expiry for Annual, and `grace_weeks` (1 to 4).

## Issuing a licence
_Status: **Live**_

**When:** a client has approved the price in writing and you have decided. **Who:** only on Gabriel's word naming the client, plan and period. Claude Code never signs a real client's licence on its own.

1. In `ops/tenants/<id>.yaml` add `billing_approval:` with `approver`, `date` and `document` (the client's approval of what it will pay). Without it a plan licence is refused for a customer.
2. Run (Flow shown; `annual` takes `--term term_months=12|24`; `perpetual` is Own):
```
ops/license.py issue <id> --plan flow --licensed-units 40 --term unit_price=1200 --confirm --requested-by "Gabriel Adeyemo, <date>, <order form>"
ops/license.py show <id>
```
3. Commit the registry change (`licences:` records every licence issued; never edit it by hand).

**What you should see:** `show` prints the licence, its serial and expiry. The signed copy is kept in `~/estavo-stack/licences/<id>/<serial>.json` (not secret). Staging tenants (`staging: true`) are licensed automatically with a 3-month demo (`ops/license.py ensure`) and need no approval record. **If it goes wrong:** "REFUSED: no billing_approval" means step 1; "REFUSED" about `--confirm` means a customer needs `--confirm --requested-by`.

Other commands: `renew <tenant> --years 1..5`, `apply <tenant> <file>` (install a licence issued earlier), `digest` (one line per tenant that needs attention).

## Licensed units, billable units and the true-up
_Status: **Live**_

`licensed_units` is the minimum agreed. Billable units follow `billable_unit_rule`: `occupied_with_floor` (occupied units, never fewer than the floor) or `all_declared`. At the end of the month the credit is charged the difference as a *true-up* if billable units exceeded the licensed number, and a statement lists it (A5). Details: `docs/spec-licence-wallet.md`.

## Renewal
_Status: **Live**_

- **Manual:** `ops/license.py renew <tenant> --years N` (on Gabriel's word, as above).
- **Paid renewal:** an Annual renewal invoice or an Own maintenance invoice is paid on the Paystack link or recorded with `ops/tenant.py invoice-paid`. Then `ops/license.py renew-paid` signs the renewal for every client with `licence_auto_renew: true` in its registry file; run hourly by cron. Annual starts on the day the paid term begins; Own moves its maintenance date at once. `--dry-run` shows what it would do and signs nothing.
- **Your switch:** `licence_auto_renew: true` is set per client, by Gabriel only. Each renewal e-mails alerts@ to you with client, plan, old and new term and invoice; a failure e-mails once per cause.

## Grace and hold
_Status: **Live**_

**One pause, whatever the cause** (Gabriel, 26 Dec). The pause begins for one of two reasons: a **lapsed licence** (an Annual term or Own maintenance that ended unpaid, or no valid licence) or an **empty credit** (the Flow plan). It does the same thing either way: it pauses **the estate's staff tools**, and **nothing a resident or a guard does**.

- **Staff tools are paused.** Every staff screen answers with the pause text (for a lapsed licence: "ESTAVO licence expired. Contact Flexsource for ESTAVO renewal."; for an empty credit: the credit's own text and a link to top up). The Master is never paused.
- **Residents are not affected.** They can always sign in, see their bills, pay online and get receipts. **Online payment is never closed** by a licence or the credit: not before the term ends, not in grace and not in the pause. The resident pages stay available.
- **Visitor codes and the gate carry on.** Residents can still issue new visitor codes; guards sign in, verify codes and log entries, and use the cleared-exits check.
- **Resident notices carry on:** invoices, reminders, receipts and check-in notices still go out by e-mail and WhatsApp, as the estate has them set. Scheduled jobs run as usual.
- **Payments are still recorded** and each receipt is still sent to the resident.

The schedule for a lapsed licence: 7 days before the end the estate enters the *cut-off*, which only means warnings begin (to the estate's staff, at 7 days and 1 day; nothing closes); then `grace_weeks` of grace (warnings only); then the pause. For an empty credit: a negative balance starts `wallet_grace_days` (default 7) and then the pause begins.

Paying, topping up or renewing lifts the pause at once.

## The signing key
_Status: **Live**_

The private key is `~/.config/estavo/licence/<kid>.key` (mode 600) on billing-main only; its public half is in `estate_ops/licensing/keys.py`. Only `ops/license.py` opens it. **Back it up:** `ops/license.py backup-keys > estavo-keys-$(date +%F).tar.age` writes the licence and Master link keys, age-encrypted to the backup key, to a file (it refuses to print to a terminal). Keep the `.tar.age` file on the Mac **and** on one separate machine or an encrypted USB drive. The **backup age key** that decrypts it is the item kept in Apple Passwords: never keep the file and that key in the same place. Re-run `backup-keys` after any key rotation and test-decrypt the new file before deleting the old one. **If the key is lost:** licences already signed keep verifying until they expire, but none can be issued or renewed; a new key would mean a new `kid` and every client re-signed.

## Verifying a licence
_Status: **Live**_

`ops/license.py show <tenant>` prints what a site holds; the site checks the signature against the public keys in the code. `ops/license.py digest` lists tenants needing attention (expiring, on hold, unlicensed).

## Licences from the console
_Status: **Live**_

**When to do this:** issuing or renewing a licence without the command line. Console > Actions > **Licence: show / issue / renew**. For a real client you type the confirming words (A1), and the command's own rules apply: **a real client's price terms must all be given and above zero** (a rent fee minimum may be an explicit 0), and the client's billing approval must be on record. A staging client is signed without the words. Nothing here ever shows key material; only `ops/license.py` opens the signing key.
