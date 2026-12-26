# A5 · Billing and licence credit

Applies to: main @ d1e6851, 26 Dec 2026  ·  Status: DRAFT for review (batch 2)

The client's prepaid balance with Flexsource is called the **licence credit** (internal name in code and commands: *wallet*). It holds only Flexsource's own prepaid fees; a client's money settles straight to the client's own Paystack subaccount and never passes through it (Paystack's no-escrow rule). Anything a client or resident reads says "licence credit" or "prepaid subscription credit", never "wallet".

## The ledger and the monthly cycle (1st debit, 20th top-up request, grace, hold)
_Status: **Live** (test mode; no real client yet)_

**The ledger.** One ledger per client and environment (test and live never mix), kept by estavo-hooks in `ledger.sqlite` and backed up nightly (A8). Entries are only ever added: a correction is a new entry with a reason. Amounts are kept in kobo and shown in naira.

| Direction | Categories |
|---|---|
| Credit | `onboarding_prepayment`, `sweep`, `topup`, `refund_reversal`, `adjustment` |
| Debit | `subscription`, `whatsapp`, `onboarding_fee`, `true_up`, `overage`, `vat`, `refund`, `rent_fee_offline`, `adjustment` |

**Which plan uses what.** Flow takes a monthly subscription from the credit. Annual and Own take no subscription: their credit is used for unit overage and WhatsApp (A3 explains the plans).

**The cycle** (Africa/Lagos time; the jobs run in estavo-hooks and catch up if a run is missed, and every posting carries a reference built from the month, so running one twice never doubles it):

1. **Onboarding.** A Flow licence works only once the *required prepayment* has arrived (the onboarding fee plus `prepay_months_at_onboarding`, default 2, months of the expected charge). Until then the client's staff see "awaiting prepayment" and nothing is debited. You record the transfer with `ops/tenant.py wallet-credit <tenant> --category onboarding_prepayment …` (below). The `onboarding_fee` is debited once, when the prepayment has arrived.
2. **The 1st, from 00:30.** The month's subscription is debited in advance (units on the 1st × `unit_price`, never below the licensed units and the monthly minimum; or the flat charge). A rental business pays by sweep and offline debits instead of a monthly charge. VAT is debited beside each charge as a `vat` entry (see the VAT section).
3. **Month end (on the next 1st).** For the month just closed, units above what the 1st debited are billed once as `true_up` (Flow) or `overage` (Annual and Own), on the peak count the site reported. A unit added mid-month pays for that month once; nothing is prorated.
4. **The 20th.** If the credit will not cover next month (the expected charge plus `wallet_buffer`), the client's Finance Office and President get a **top-up request** for the gap, with a pay link. One request per month.
5. **Grace and the credit pause.** If a debit leaves the credit below zero, grace starts (`wallet_grace_days`, default 7); if the credit is still below zero when grace ends, **staff tools are paused**. **Nothing else changes for an empty credit:** the gate keeps verifying codes, new codes can still be issued, and residents can still sign in, pay and get receipts. A sweep or top-up that brings the balance back to zero or above lifts the pause on its own. A *lapsed licence* (Annual and Own) pauses the same staff tools in the same way and nothing else; see A3.

**Look at a client:** `ops/tenant.py wallet <tenant>` prints the plan, the balance, the expected monthly charge, the target balance, `negative_since`, `required_prepayment`, whether the licence is `activated`, the unit report and the latest entries. The console shows the same on `/console/client` (A1).

## The sweep: formula, cap, target
_Status: **Live** (Flow only)_

For every online payment to a Flow client, estavo-hooks works out Flexsource's share **before** the payment starts and attaches a per-payment split group, so Paystack pays the client's subaccount and Flexsource's account in one step. The share is recorded as pending and confirmed when Paystack confirms the payment; a failed or abandoned payment cancels it.

- **Per-unit basis:** `share = min(sweep_cap_percent × payment, max(0, target − balance − sweeps still pending))`. `sweep_cap_percent` is a term of **each client's licence** (default 3, at most 10), so the cap is "the percentage in the agreement". The **target** is `wallet_target_months × (next month's charge, VAT included) + wallet_buffer`: next month's charge is the billable units (never below the licensed units) times the unit price, or the monthly minimum if higher; `wallet_target_months` defaults to 1 (at most 3) and `wallet_buffer` to 0. Once the credit reaches the target the share is zero, and it is always zero for the flat basis, Annual and Own.
- **Percent-of-rent basis (rentals):** the share is `rent_fee_percent` of the rent part of the payment, not limited by the target; levies and other charges in the same payment are never swept. **Coming** with the rentals module.
- The sweep continues during grace and hold, at the cap, so the credit recovers without anyone acting.
- **The one invariant:** no path lets Flexsource's main account receive a client's share, other than Flexsource's own fee through the sweep, a licence top-up or an invoice payment. Offline payments recorded by staff are never swept. Refunds never touch the sweep.

## A worked month
_Status: **Live** (illustrative numbers: the unit price is a placeholder until you set the client's real one)_

A Flow client on the per-unit basis: 40 billable units at ₦1,000 a unit, VAT 7.5% on top, a 3% cap, target of one month, no buffer. **The next month's charge, VAT included, is ₦43,000**, so the target is ₦43,000.

| When | What happens | Credit |
|---|---|---|
| 31 Jan | Opening balance | ₦60,000 |
| 1 Feb, 00:30 | Two entries: `subscription` ₦40,000 and `vat` ₦3,000 (together ₦43,000) | ₦17,000 |
| 1 to 19 Feb | Residents pay ₦500,000 online in five payments of ₦100,000. Each share is `min(3% of ₦100,000 = ₦3,000, target − balance)`, which is ₦3,000 each time; five `sweep` credits | ₦32,000 |
| 20 Feb | The credit (₦32,000) is below next month's charge (₦43,000): the Finance Office and the President get a **top-up request for the gap, ₦11,000**, with a pay link (one request a month) | ₦32,000 |
| 22 Feb | The Finance Office tops up ₦15,000 by card. The card fee is added on top for the payer and the full ₦15,000 is credited; a receipt `RCT-…` is issued | ₦47,000 |
| 1 Mar, after 00:30 | February's **statement** is issued with its **Tax Invoice** `FLX-…`. The statement lines: opening ₦60,000; subscription ₦40,000; VAT ₦3,000; sweeps +₦15,000 (five, itemised); top-up +₦15,000; closing ₦47,000. The invoice: net ₦40,000, VAT ₦3,000, gross ₦43,000. Then March's own debit follows | ₦47,000, then ₦4,000 after March's ₦43,000 |

Had the credit stayed below the charge on 1 Mar, the balance would have gone negative, grace would have started, and staff tools would have paused only after the grace days, with the sweep continuing at the cap in the meantime.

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

- **Annual:** an invoice for the whole next term is issued `renewal_invoice_days` (default 30) before the term ends: `annual_price × term_months ÷ 12`, less the licence's prepay discount, which is **10% for a 12-month term and 15% for 24** (set when the licence was signed; A3). If the term lapses unpaid: warnings from 7 days before it ends, grace, then hold, which pauses staff tools only (A3). Residents keep paying throughout.
- **Own:** an invoice for a year of `annual_maintenance` is issued 30 days before `maintenance_paid_until`.
- They share the `FLX-<year>` numbering, carry VAT from the platform settings, are held with an alert while the tax number is missing, and are e-mailed once to the Finance Office and President.
- **Pay link:** the client can pay the invoice by card on `/subscription-credit`; that payment goes to Flexsource's main account, is recorded, and is receipted.
- **Reminders** go out as the term end approaches: 14 days left, 7 days, the day itself, and once in grace.
- **How a paid renewal becomes a renewed licence (exactly):** a card payment on the invoice, or a bank transfer you record with `ops/tenant.py invoice-paid <FLX-number> --reference <bank reference>`, marks the invoice paid. `ops/license.py renew-paid` runs every hour at :05 and, **only for clients with `licence_auto_renew: true` in their registry file**, signs the renewal within the hour (Annual from the day the paid term begins; Own moves its maintenance date at once) and e-mails alerts@ to you. **For any other client you renew by hand** (`ops/license.py renew`, on your word, A3). Renewal is never a side effect of paying.
- **What the client is told:** right after `renew-paid` has renewed the licence and marked the invoice done, it runs the client's own site to e-mail the Finance Office and the President, **from billing@**: "Your licence is renewed until <date>" (Annual) or "Maintenance renewed until <date>" (Own), with the `FLX-` invoice number and the `RCT-` receipt number. A failure to send is e-mailed to you once and never undoes the renewal. A renewal you make by hand with `ops/license.py renew` sends no such e-mail.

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

## Bank transfer details (platform settings)
_Status: **Live**_

Where a client pays you by bank transfer is shown in a **Bank transfer** box on its `/subscription-credit` page, with the client's own reference `<short_code>-LIC` (for example `DEM-LIC`) to be used as the narration **for a credit top-up**. **For a renewal or maintenance invoice** the client writes the invoice's `FLX-` number as the narration instead, and you record the transfer against that invoice (`ops/tenant.py invoice-paid <FLX-number> --reference <bank reference>`). The details are three platform settings, kept like the VAT keys (dated, append-only, with who, when and why), and **you enter them yourself; they are never in code, fixtures, tests or documents**:

```
ops/tenant.py platform-setting bank_name "<bank>" --reason "<why>"
ops/tenant.py platform-setting bank_account_name "<name on the account>" --reason "<why>"
ops/tenant.py platform-setting bank_account_number "<10 digits>" --reason "<why>"
```
They apply from the day you set them (they are only shown, like the tax number). Until all three are set the box tells the client to contact Flexsource. When a transfer arrives you record it as before (`ops/tenant.py wallet-credit … --category topup --reference <bank reference>`, or `invoice-paid`), and a receipt follows.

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
_Status: **Built, off by default** (merged 27 Dec). Nothing is counted or charged until WhatsApp is switched on for a client (A7)_

**What is counted.** estavo-hooks reads Meta's status events (the same ones it forwards to the sites) and records every message Meta **priced**, once per message, with its day and Meta's category (utility, authentication, marketing, service). Only clients whose number sits on **Flexsource's** WhatsApp Business Account are counted: an estate with its own account pays Meta itself. The count lives in the hooks ledger, not on the site, so a site cannot under-report it.

**What is charged, monthly in arrears** (with the month-end jobs): the billable messages, oldest first, less the licence's `whatsapp_allowance_per_month` (Annual: 500; Flow and Own: none unless the licence says), each at **Meta's US-dollar price for its category** times the **naira-per-dollar rate in force on that message's day**, plus `whatsapp_margin_percent` (default 20). Free service conversations (Meta marks them not billable) are recorded and cost nothing. VAT is added as for any charge. The debit's line on the statement names the counts, the allowance used and **the rates it used** (for example `utility USD 0.0200 from 2027-01-01; USD/NGN 1650 from 2027-02-01`).

**The rate table is yours to keep current** (platform settings: dated, append-only, with who and why):
```
ops/tenant.py platform-setting wa_rate_utility 0.0200 --effective 2027-01-01 --reason "Meta rate card"     # US dollars per message
ops/tenant.py platform-setting wa_rate_authentication|wa_rate_marketing|wa_rate_service <usd> --reason "..."
ops/tenant.py platform-setting usd_ngn_rate 1650 --reason "what the bank charged on Meta's last payment"   # naira per US dollar, monthly
```
Enter Meta's rate card in dollars **when Meta changes it**, and `usd_ngn_rate` **each month** from the rate your bank actually charged on Meta's last payment (not the CBN rate). A new value may take effect from the 1st of the current month at the earliest, never earlier. **A month with no dollar rate for a category it used, or no `usd_ngn_rate` on a day it used, is held back**, with one alert (`wa_rate_missing`, A9); it is charged, once, as soon as the value is set. `ops/tenant.py wa-usage <tenant> YYYY-MM` shows a month's counts, its price and the rates used without posting anything.
