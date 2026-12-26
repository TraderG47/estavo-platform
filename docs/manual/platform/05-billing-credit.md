# A5 · Billing and licence credit

Applies to: main @ 1249f42, 26 Dec 2026  ·  Status: DRAFT for review (batch 2)

The client's prepaid balance with Flexsource is called the **licence credit** (internal name in code and commands: *wallet*). It holds only Flexsource's own prepaid fees; a client's money settles straight to the client's own Paystack subaccount and never passes through it (Paystack's no-escrow rule). Anything a client or resident reads says "licence credit" or "prepaid subscription credit", never "wallet".

## The ledger and the monthly cycle (1st debit, 20th top-up request, grace, hold)
_Status: **Live** (test mode; no real client yet)_

**The ledger.** One ledger per client and environment (test and live never mix), kept by estavo-hooks in `ledger.sqlite` and backed up nightly (A8). Entries are only ever added: a correction is a new entry with a reason. Amounts are kept in kobo and shown in naira.

| Direction | Categories |
|---|---|
| Credit | `onboarding_prepayment`, `sweep`, `topup`, `refund_reversal`, `adjustment` |
| Debit | `subscription`, `whatsapp`, `onboarding_fee`, `true_up`, `overage`, `vat`, `refund`, `rent_fee_offline`, `adjustment` |

**Which plan uses what.** Flow takes a monthly subscription from the credit. Annual and Own take no subscription: their credit is used for unit overage and, later, WhatsApp (A3 explains the plans).

**The cycle** (Africa/Lagos time; the jobs run in estavo-hooks and catch up if a run is missed, and every posting carries a reference built from the month, so running one twice never doubles it):

1. **Onboarding.** A Flow licence works only once the *required prepayment* has arrived (the onboarding fee plus `prepay_months_at_onboarding`, default 2, months of the expected charge). Until then the client's staff see "awaiting prepayment" and nothing is debited. You record the transfer with `ops/tenant.py wallet-credit <tenant> --category onboarding_prepayment …` (below). The `onboarding_fee` is debited once, when the prepayment has arrived.
2. **The 1st, from 00:30.** The month's subscription is debited in advance (units on the 1st × `unit_price`, never below the licensed units and the monthly minimum; or the flat charge). A rental business pays by sweep and offline debits instead of a monthly charge. VAT is debited beside each charge as a `vat` entry (see the VAT section).
3. **Month end (on the next 1st).** For the month just closed, units above what the 1st debited are billed once as `true_up` (Flow) or `overage` (Annual and Own), on the peak count the site reported. A unit added mid-month pays for that month once; nothing is prorated.
4. **The 20th.** If the credit will not cover next month (the expected charge plus `wallet_buffer`), the client's Finance Office and President get a **top-up request** for the gap, with a pay link. One request per month.
5. **Grace and hold.** If a debit leaves the credit below zero, grace starts (`wallet_grace_days`, default 7), then hold. A sweep or top-up that brings the balance back to zero or above ends grace or hold on its own. **Hold limits staff tools only; residents can always pay.**

**Look at a client:** `ops/tenant.py wallet <tenant>` prints the plan, the balance, the expected monthly charge, the target balance, `negative_since`, `required_prepayment`, whether the licence is `activated`, the unit report and the latest entries. The console shows the same on `/console/client` (A1).

## The sweep: formula, cap, target
_Status: **Live** (Flow only)_

For every online payment to a Flow client, estavo-hooks works out Flexsource's share **before** the payment starts and attaches a per-payment split group, so Paystack pays the client's subaccount and Flexsource's account in one step. The share is recorded as pending and confirmed when Paystack confirms the payment; a failed or abandoned payment cancels it.

- **Per-unit basis:** `share = min(sweep_cap_percent × amount, max(0, target − balance − sweep already pending))`. `sweep_cap_percent` defaults to 3 (maximum 10). The target is next month's expected charge plus `wallet_buffer` (times `wallet_target_months`, default 1, maximum 3). Once the credit reaches the target the share is zero, and it is zero for the flat basis, Annual and Own.
- **Percent-of-rent basis (rentals):** the share is `rent_fee_percent` of the rent part of the payment, not limited by the target; levies and other charges in the same payment are never swept. **Coming** with the rentals module.
- The sweep continues during grace and hold, at the cap, so the credit recovers without anyone acting.
- **The one invariant:** no path lets Flexsource's main account receive a client's share, other than Flexsource's own fee through the sweep, a licence top-up or an invoice payment. Offline payments recorded by staff are never swept. Refunds never touch the sweep.

## Top-ups and receipts (`RCT-`)
_Status: **Live**_

A client tops up on `/subscription-credit` (Finance Office or President): a Paystack payment to Flexsource's main account with the purpose "licence top-up", tied to the client's prefix and with no client split. A top-up paid by bank transfer is recorded by you:

```
ops/tenant.py wallet-credit <tenant> --category topup --amount 25000 --reason "Transfer <bank reference>" --reference <bank reference>
```

Every top-up payment gets one **receipt for licence credit**, numbered `RCT-<year>-<serial>` (one sequence per year). It is a receipt, not a tax invoice. Sweeps get no receipts of their own; they are itemised on the monthly statement with a monthly total. Receipts are listed and downloadable on the client's `/subscription-credit` page and on `/console/client`.

## Statements and Tax Invoices (`FLX-`)
_Status: **Live**_

After the 1st's debits, estavo-hooks issues, once per client, environment and closed month, a **statement** (opening balance, subscription, true-up or overage, VAT, sweeps, top-ups, adjustments, closing balance) and, if the month had charges, a **Tax Invoice** numbered `FLX-<year>-<serial>`, one sequence per year across all clients. Both are drawn from a snapshot made at issue and never edited. Staff get both PDFs by e-mail from billing@ and can download them on `/subscription-credit`.

- **A Tax Invoice is never issued without Flexsource's tax number.** The month is held (the later months wait, to keep the numbering in order) and an `invoice_held` alert is raised once. The invoice is issued by the next job run after the number is set (VAT section below).
- List what was issued: `ops/tenant.py statements [tenant]`.

## Annual and Own invoices: pay links and reminders
_Status: **Live**_

- **Annual:** an invoice for the whole next term is issued `renewal_invoice_days` (default 30) before the term ends: `annual_price × term_months / 12` less the prepay discount (10% for 12 months, 15% for 24).
- **Own:** an invoice for a year of `annual_maintenance` is issued 30 days before `maintenance_paid_until`.
- They share the `FLX-<year>` numbering, carry VAT from the platform settings, are held with an alert while the tax number is missing, and are e-mailed once to the Finance Office and President.
- **Pay link:** the client can pay the invoice by card on `/subscription-credit`; that payment goes to Flexsource's main account, is recorded, and is receipted.
- **Reminders** go out as the term end approaches: 14 days left, 7 days, the day itself, and once in grace.
- **A bank transfer** is recorded by you: `ops/tenant.py invoice-paid <FLX-number> --reference <bank reference>`. **Renewal is not automatic:** after recording the payment you renew the licence yourself (A3: `ops/license.py renew`, or `renew-paid` for a client set up for it).

## VAT platform settings and the TIN (`platform-setting`, `platform-settings`)
_Status: **Live**_

Flexsource's VAT is data, not code: dated, append-only rows in the ledger (who, when, why and from which day are the audit trail).

| Key | Default | Meaning |
|---|---|---|
| `vat_registered` | true | false: no VAT line, documents are "Invoice", nothing is payable |
| `prices_include_vat` | false | false: prices are quoted before VAT and each charge is debited with a `vat` entry beside it; true: VAT is extracted from the price |
| `vat_rate` | 7.5 | percent, 0 to 100 |
| `flexsource_tax_id` | unset | the tax number printed on every Tax Invoice (5 to 40 characters) |

```
ops/tenant.py platform-settings                       # in force now, and the full history
ops/tenant.py platform-setting vat_rate 7.5 --reason "FIRS notice" --effective 2027-02-01
```

A reason is required. A change to a key that already has a value applies from the **1st of next month at the earliest**, never to a month already begun and never to an invoice already issued (each keeps the rate and tax number it was issued with). The tax number is the one exception: it applies from the day set, because it is only printed. Until `flexsource_tax_id` is set, no Tax Invoice is issued. Changing these from the console is **Coming** (console v2). The accountant's view on VAT for prepayments versus charges is still open (Q50).

## `platform-ledger`
_Status: **Live**_

`ops/tenant.py platform-ledger YYYY-MM` prints Flexsource's own books for a month, from the issued statements: **credit received** from clients (a liability until debited), **income recognised** (the charges debited) and **VAT payable**, plus the number of invoices. The console shows the current month on `/console/platform`.

## Manual credit and debit adjustments: who may, audit trail
_Status: **Live**_

Only the Master, on billing-main:

```
ops/tenant.py wallet-credit <tenant> --category C --amount NAIRA --reason R [--reference REF]
ops/tenant.py wallet-debit  <tenant> --category adjustment --amount NAIRA --reason R
```

By hand a credit may be only `onboarding_prepayment`, `topup`, `refund_reversal` or `adjustment`; the only debit by hand is `adjustment`. Every other entry is made by a job. A reason of at least three characters is required. Each entry records the category, amount, reference, reason and **your host user name** (not typed in), and entries are never edited or deleted; to undo one, post the opposite entry with a reason that names the original. The entries show on `ops/tenant.py wallet`, on the client's statement and on `/console/client`.

## WhatsApp metering
_Status: **Coming** (3w-2, after the WhatsApp phase is merged)_

The design: usage is debited monthly in arrears from the WhatsApp status log, by Meta's pricing category times Meta's rate (held in a platform rate table only you can edit, dated), plus `whatsapp_margin_percent`; free service conversations are shown at ₦0. Nothing is metered today because WhatsApp sending is off (A7).
