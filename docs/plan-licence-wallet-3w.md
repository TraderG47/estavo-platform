# Phase 3w: the licence wallet (plan, 21 Dec 2026)

Plan only; nothing is built. It implements [`spec-licence-wallet.md`](spec-licence-wallet.md), which replaces spec 9.5 (models A/B/C) and phase 3a.

**Defaults decided 23 Dec (Q47–Q52):** 2 prepaid months, 7-day grace, billable units = occupied units with the licensed count as the floor, prices and the VAT check later (placeholders until then). Annual: 10% / 15% for 12 / 24 months, a 500-message WhatsApp allowance a month, the renewal invoice 30 days before expiry. Own: ₦500,000 plus ₦250,000 a year. The customer-facing name is "prepaid subscription credit" (Paystack's no-escrow rule, see the spec).

## What is reused, what is deleted
**Reused (already on main):** 1a licence grace and hold (the wallet drives them); 3b test/live separation (wallets are per client and environment); 3c and 3e (the split status, the change history, the alerts, the no-split guard); the Q38 mechanism (a per-payment split group, all-proportional, attached by `split_code`); hooks' append-only platform ledger; the signed licence and `ops/license.py`; the Master Action Log.

**Deleted:** the retired 3a branch (`feature/phase3a-tech-fee`: `estate_ops/tech_fee.py`, its tests, a licence-core extension; about 660 lines on top of phase 5): it is never merged, and stays only as a reference branch. Resident fee lines, fee-first allocation, fee-only payments, the resident lockout and the "online-only fee line" are not built at all. Rentals fee modes 1 and 2 and the fee/VAT parts of R3 are dropped (R3 shrinks by about 2-3 days).

## Three plans (addendum, 21 Dec)
The signed licence has `plan` = `flow` | `annual` | `perpetual`; the wallet model is Flow. All three share the wallet for WhatsApp metering and unit overage, the licensed-units rule, and grace and hold. What each plan adds:
- **Flow**: everything below (the monthly debit on the 1st, the sweep, the 20th top-up request).
- **Annual**: the existing term licence (12 or 24 months, in 1a) with the upfront discount in the price; a **renewal invoice job** (a statement-style VAT invoice from Flexsource about 30 days before expiry; payment recorded by the Master with `ops/license.py renew`, which already exists); no sweep, no monthly debit; an unpaid renewal runs into the existing expiry, grace, hold.
- **Own (perpetual)**: the existing perpetual licence with a new **`maintenance_paid_until`** date: an **annual maintenance invoice job**, payment recorded by the Master; maintenance overdue starts grace, then hold, as an expiry does (the licence core treats it like one, so a perpetual licence without maintenance terms still never expires).
- **Overage** (units above the licensed count) is billed from the wallet at the Flow unit price (or `overage_unit_price`) on all plans; an Annual or Own client keeps a wallet only for that and WhatsApp, and gets the same top-up request on the 20th when it is short of the expected metered charge.

## Where things live
- **The wallet is in estavo-hooks' platform ledger**, the single source of truth (append-only SQLite, one wallet per client and environment). The site shows it read-only through hooks' internal API; nothing is copied.
- **The site** counts billable units and reports them; it shows the client's staff a read-only "Licence wallet" page (balance, entries, statements, a top-up pay link).
- **The licence** (signed) carries every price and rule; estate staff cannot change them.

## New pieces
**Licence fields** (signed, Master-only): `billing_basis` (per_unit, percent_of_rent, flat), `unit_price`, `billable_unit_rule`, `minimum_monthly_charge`, `licensed_units`, `rent_fee_percent`, `rent_fee_minimum_per_unit`, `flat_monthly_charge`, `onboarding_fee`, `prepay_months_at_onboarding`, `sweep_cap_percent`, `wallet_target_months`, `wallet_buffer`, `annual_prepay_discount_percent`, `whatsapp_margin_percent`, `vat_percent`; the approval record (who, when, document) in the registry, and `ops/license.py issue` refuses without it.

**hooks tables** (all append-only): `wallet_entries` (credit or debit, category, amount, reference, reason, by), `sweep_pending` (one row per payment: pending, confirmed or cancelled), `unit_reports` (per client and month: count on the 1st, the peak, licensed units), `rate_table` (Meta's rate per category with an effective date, Master-only), `statements` (per client and month, with the VAT invoice number).

**Site doctype:** `Licence Unit Month` (month, count on the 1st, peak, licensed units, notified on): the peak is updated whenever a unit or occupancy changes, so the true-up needs no daily snapshot. Everything else is a page reading hooks.

**hooks API (internal):** wallet balance and entries, the units report (from the site), the wallet status (for grace and hold), statements, a top-up session (purpose "licence top-up": Flexsource's main account, tied to the client's prefix, no client split).

## The sweep (hooks)
- Before a payment is initialised, hooks works out Flexsource's share: `min(sweep_cap_percent x amount, max(0, target - balance - pending))` for per-unit; the rent fee on the rent part for rentals (the site sends the rent part); 0 for flat.
- With a share above 0, hooks creates a per-payment split group (the client's amount to its subaccount, the rest to Flexsource, `all-proportional`) and attaches it to the checkout or the transfer; with 0 it uses the existing subaccount path. A pending credit is recorded; `charge.success` confirms it (idempotent), a failed or expired payment cancels it. Never on refunds, offline payments or a staging client in live mode; it continues during grace and hold.

## Jobs (hooks' own scheduler, Africa/Lagos time)
- **The 1st, 00:30:** debit the month in advance (from the site's count on the 1st, never below `licensed_units`); issue the statement and VAT invoice for the closed month. A balance below zero starts grace (default 7 days), then hold.
- **The 20th:** if the balance is below next month's charge plus the buffer, a top-up request to the client's Finance Office and President (email, WhatsApp to staff, a desk notice, with a pay link): hooks asks the site to send it.
- **Month end:** the true-up (whole extra months for units above the count debited on the 1st), WhatsApp usage in arrears, and rent fees on rent recorded offline.
- **Wallet to licence:** the site reads hooks' wallet status (hourly and after each debit); `licensing.api._compute` treats a negative balance as grace, then hold; a top-up or sweep that brings the balance to 0 or above ends it with no manual step.

## Licensed units (2a)
Units are never refused; billing follows max(licensed units, the peak in the month). A notice goes to the client's Finance Office, President and the Master when the count first exceeds the licence; the console flags a client 2 months running above its licence (data for console v1).

## Statements and VAT
A monthly PDF statement per client (opening balance, subscription, WhatsApp usage, sweep credits, top-ups, adjustments, closing balance) and a VAT invoice for the month's charges, rendered in hooks (the image has wkhtmltopdf) on Flexsource's letterhead. Platform-ledger entries: wallet received (liability), charges recognised when debited, VAT payable. The VAT timing waits for the accountant (Q50).

## Split in two, because of phase 2
**3w-1** (everything above except WhatsApp metering) can be built on main now. **3w-2** (WhatsApp metering from the status log, and the rate table's use) needs phase 2's status log, which is not on main yet; it follows when phase 2 merges.

## Estimate (working days, build and test)
| Block | Days |
|---|---|
| Licence fields incl. `plan`, per-plan validation, `ops/license.py`, registry approval | 3 |
| Wallet ledger and API, test/live, adjustments, onboarding activation | 2.5 |
| The sweep (share, split group, pending/confirm/cancel, rentals basis) | 3.5 |
| Unit counting, peak, true-up, notices | 2.5 |
| Monthly jobs, top-up requests, wallet to grace/hold | 3 |
| Annual renewal invoices and Own maintenance (invoice jobs, `maintenance_paid_until`, grace/hold) | 2 |
| Statements, VAT invoice, ledger entries | 2.5 |
| The client's wallet page and top-up pay page | 1.5 |
| Integration on staging in test mode (one full month simulated) | 1.5 |
| **3w-1** | **19-24** |
| **3w-2**: WhatsApp metering and rate table | 2-3 |
| **3w total** | **21-27** |
R3 of the rentals module shrinks by 2-3 days (no fee modes or VAT lines). Net effect on the queue: +18-25 days before the rental go-live.

## Where it goes in the queue (proposal)
**Merges (6, 4, 5r, 7) → 3w-1 → console v1 → merge 5 and 2 → 3w-2 and console v2 → rentals R1-R6 → go-live.**
- Before any live client, because no client can be billed without it: 3w-1 is on the critical path to go-live, console v2 is not.
- Before console v1, so v1's wallet, statement and licence-field views have data to show; v1 stays read-only.
- Before rentals, because R3's fee side is the sweep on `percent_of_rent` (R3 then only needs the rent part in the payment).
- 3w-2 waits for phase 2; console v2's wallet actions, rate table editor and licence editing follow 3w-1.
