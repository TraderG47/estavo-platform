# ESTAVO billing: licence wallet with automatic sweep

Status: design, 21 Dec 2026 (Gabriel approved the approach). For estavo-platform. **Replaces** the 20 Dec fee models A/B/C (spec 9.5) and phase 3a's resident-paid Technology Service Fee. Questions Q39, Q41 and Q42 are no longer needed; Q40 and Q43 are answered here.

## Terminology and compliance (Paystack, 23 Dec)
Paystack forbids escrow or holding third-party funds. This design complies: **client money settles directly to the client's own subaccount**, and what Flexsource holds is **only its own prepaid fees**. So, in code comments, docs and anything a customer or resident reads, the balance is called the **prepaid subscription credit** (or **licence credit**), never a "wallet"; internal names (tables, functions, this file's name) may keep "wallet". The one invariant to keep and to test: **no path lets Flexsource's main account receive a client's share**, other than Flexsource's own fee through the sweep, or a client's licence top-up. For a split group, the amount that falls to the main account is the computed sweep share and nothing else.

## 0. Three licence plans (addendum, 21 Dec)

The wallet model below is **one of three plans**; the signed licence field **`plan`** is `flow`, `annual` or `perpetual`. The existing perpetual and term (annual) licence handling is kept.

| Plan | What the client pays | Sweep | Wallet used for |
|---|---|---|---|
| **ESTAVO Flow** (the model of sections 1-9) | a monthly subscription debited from the wallet, per unit or as a percentage of rent | on, capped | the subscription, WhatsApp, true-up |
| **ESTAVO Annual** (a bulk subscription) | a fixed 12- or 24-month term **prepaid upfront at a discount (10% for 12 months, 15% for 24)**, then a **renewal invoice 30 days before expiry** | **off** | WhatsApp usage and unit overage only |
| **ESTAVO Own** (perpetual) | a **one-off licence fee (₦500,000)** plus an **annual maintenance** fee (₦250,000 a year), hosted by Flexsource | **off** | WhatsApp usage and unit overage only |

Shared by all three plans:
- the wallet for metered WhatsApp (section 6), debited monthly in arrears, and topped up by the client (section 8);
- the licensed-units rule (2a): units above `licensed_units` are never refused and are billed at the **Flow unit price** unless the licence sets another (`overage_unit_price`), from the wallet;
- **grace and hold** (1a) apply to all three: an unpaid renewal (Annual), unpaid maintenance (Own) or an empty wallet (all three, for metered costs and overage) starts grace, then hold. Hold restricts staff tools only, never residents paying.

Plan-specific licence fields (signed, Master-only, editable per client; the values above are the defaults of 23 Dec): Annual: `term_months` (12 or 24), `annual_price`, `prepay_discount_percent`, `renewal_invoice_days` (30), `whatsapp_allowance_per_month` (500, then metered); Own: `licence_fee`, `annual_maintenance`, `maintenance_paid_until`. In the sections below, "the subscription" and "the sweep" apply to Flow; Annual and Own take no subscription from the wallet and have no sweep.

## 1. Principle

- **The client owes Flexsource, the residents don't.** The client is the estate, the landlord or the rental business. Residents and renters never see an ESTAVO fee line, are never locked out over Flexsource's fee, and can always pay their dues and get receipts.
- **Prepaid:** each client keeps a prepaid **licence wallet** with Flexsource. Every month's subscription is taken from the wallet **at the start of the month**.
- **Automatic collection:** a small, capped share of each online payment (the **sweep**) refills the wallet. Clients top up by transfer only when the sweep falls short.
- **Enforcement through the licence:** an empty wallet leads to grace, then hold (already built in 1a). Hold restricts staff tools only, never residents paying.

## 2. Licence fields (signed; set by the Master only)

These are added to the signed licence, so estate staff can never change them:
- `plan`: `flow`, `annual` or `perpetual` (section 0), and the plan-specific fields listed there.
- `billing_basis` (Flow): `per_unit` (estates) or `percent_of_rent` (rentals), or `flat` (a negotiated amount paid offline: the sweep is off and the client is invoiced only).
- `unit_price` (₦ per billable unit per month) and `billable_unit_rule` (default: units with an active occupant or lease on the 1st), with `minimum_monthly_charge`.
- `rent_fee_percent` and `rent_fee_minimum_per_unit` (rentals).
- `flat_monthly_charge` (flat basis).
- `onboarding_fee` and `prepay_months_at_onboarding` (default 2).
- `sweep_cap_percent` (default 3% of each online payment) and `wallet_target_months` (default 1, meaning refill to next month's charge) plus `wallet_buffer` (₦, default 0).
- `annual_prepay_discount_percent` (default 10%).
- `whatsapp_margin_percent` (on top of Meta's cost).
- `vat_percent` (default 7.5%), applied to Flexsource's charges.
- The approval record: who approved for the client, the date, and the document. It's stored in the registry, and `ops/license.py` refuses to issue a licence without it (Q40).

Placeholder prices are in the registry until Gabriel sets real ones.

### 2a. Licensed units and growth

- **`licensed_units`** (signed) is the number of units agreed with the client. It's a **minimum commitment, not a ceiling**: the client is never billed for fewer units.
- **ESTAVO never refuses a new unit.** The estate's operations must never be blocked over licensing. Unit 21 on a 20-unit licence is accepted and billed.
- **Billing follows actual units:** billable units for a month = **max(licensed_units, the peak count of billable units during that month)**, using `billable_unit_rule`.
  - On the 1st, the month is debited in advance on the current count, never below `licensed_units`.
  - At month end, a **true-up** debits whole extra months for any units above that number at any time in the month: no proration, so a unit added mid-month pays for that month once. Removing units before the 1st and adding them back afterwards gains nothing.
- **Notices:**
  - When the count first goes above `licensed_units`, the client's Finance Office and President, and the Master, get a notice: "You now have N units; billing will follow N from <date>."
  - The console flags clients whose actual count has been above their licence for 2 months running, so the Master can re-issue the licence at the new count.
- **Going down:** `licensed_units` can be lowered only when the Master re-issues the licence (normally at renewal), never by the client deleting units.
- **Optional bands** (later, if Gabriel wants volume pricing): the unit price is set by the band the count falls in, for example 1–50, 51–200, 201+. Off by default.

## 3. The wallet

- **One wallet per client and environment** (test and live are never mixed). It's a ledger of entries:
  - credits: onboarding prepayment, sweep, top-up, refund reversal, Master adjustment (with a reason);
  - debits: monthly subscription, WhatsApp usage, onboarding fee, refund, Master adjustment (with a reason).
- **The balance is a Flexsource liability (customer prepayment) until it's used.** It's recorded in the platform ledger. A wallet entry is never edited or deleted; corrections are new entries.
- **Visible to the client's staff** (Finance Office and President): balance, entries and statements. Read-only.

## 4. Monthly cycle

1. **Onboarding:** the client pays the onboarding fee plus `prepay_months_at_onboarding` × the expected monthly charge into the wallet. The licence activates only when this is received.
2. **The 1st of the month, 00:30:** count the billable units (or take the flat charge), work out the month's subscription, and **debit it in advance**. Issue the monthly statement and VAT invoice (section 7).
3. **During the month,** the sweep refills the wallet towards the target (section 5).
4. **The 20th:** if the balance is below next month's expected charge plus the buffer, send the client's Finance Office and President a **top-up request** for the gap (email + WhatsApp to staff + a desk notice), with a pay link.
5. **The 1st again:** if the balance can't cover the new month's subscription, the debit still posts, the balance goes negative, and **licence grace** starts (default 7 days). After that comes **hold**, as built in 1a. A top-up or sweep that brings the balance to zero or above ends grace or hold automatically.
6. **End of month:** WhatsApp usage is debited in arrears (section 6).

## 5. The sweep (estavo-hooks)

For every online payment to a client, hooks works out Flexsource's share **before** initialising the payment, and attaches a per-payment split group (as proven in Q38):

- **Per-unit and flat:** `share = min(sweep_cap_percent × amount, max(0, target − balance − sweep already pending))`, where the target is next month's expected charge plus the buffer. The share is 0 once the target is reached, and 0 for the `flat` basis.
- **Rentals (`percent_of_rent`):** the share is the rent fee on the rent part of the payment (`rent_fee_percent`, at least the per-unit minimum). It's charged on every rent payment, not capped by the target. Levies and other charges in the same payment are never swept.
- The share is recorded as a pending wallet credit when the payment starts, and confirmed when Paystack confirms the payment. A failed or abandoned payment cancels it.
- Paystack fees are borne proportionally (as tested in Q38).
- **The sweep never** takes more than the cap from any payment, touches money in a refund, or applies on a staging client in live mode.
- **During grace or hold,** the sweep continues at the cap, so the wallet recovers without manual action.
- **Offline payments** recorded by staff are never swept. For rentals, the rent fee on rent recorded offline is debited from the wallet at month end, itemised.

## 6. WhatsApp and other metered costs

- **Monthly in arrears,** from each client's WhatsApp Status Event log: messages by Meta pricing category (utility, authentication, marketing, service), multiplied by Meta's rate, plus `whatsapp_margin_percent`.
- **Meta's rates** are held in a platform rate table that only the Master can edit, with an effective date per rate. Each statement shows the rate version it used.
- Free service conversations are recorded and shown, but cost ₦0.
- Later metered items (SMS, for example) follow the same pattern.

## 7. Statements, VAT and accounting

- **A monthly statement per client** (PDF, Flexsource letterhead), showing:
  - opening balance;
  - the subscription debited (units × price, or flat, or rent fees itemised);
  - WhatsApp usage;
  - sweep credits (count and total);
  - top-ups;
  - adjustments;
  - closing balance.
- **A VAT invoice from Flexsource** for the month's charges (subscription, usage, onboarding fee), with VAT at `vat_percent`. Sweep credits and top-ups are payments on account, not income. (Have Flexsource's accountant confirm the VAT timing.)
- **Platform ledger entries:** wallet received (liability), charges recognised as income when debited, and VAT payable.

## 8. Top-ups, annual prepay and refunds

- **Top-up options:**
  - a pay page for the client (Finance Office or President), through Paystack to Flexsource's main account, with the purpose "licence top-up" tied to the client's prefix and no client split;
  - a bank transfer recorded by the Master with a reference.
- **Annual prepay:** paying 12 months upfront gets `annual_prepay_discount_percent` off. The sweep switches itself off while the balance is above the target, so effectively until near the end of the prepaid year.
- **Termination:** the remaining balance is refunded or credited under the contract. It's recorded and approved by the Master, and logged.

## 9. Rentals (from the rentals spec, replaces its section 8)

- The basis is `percent_of_rent`, with a minimum per unit. Rent is swept on each online payment (section 5), and rent paid offline is debited at month end.
- At onboarding, the prepayment is one month's expected rent fee, held as a deposit against offline debits.
- A landlord who pays a negotiated fee offline uses the `flat` basis: no sweep, invoiced from the wallet.
- No ESTAVO fee or VAT line ever appears on a renter's invoice. Rentals fee modes 1 and 2 are dropped. Q43 is answered: rentals use the same wallet.

## 10. What changes in the code

- **Phase 3a:** replaced by this phase ("3w", licence wallet). Resident fee lines, fee-first allocation, fee-only payments, the resident lockout and the "online-only fee line" are all removed.
- **Spec 9.5 (models A/B/C):** replaced by this document. The A/B/C decision log entries are marked superseded.
- **Reused:** 3e per-payment split groups, 1a licence grace and hold, 3b test/live separation, the platform ledger, and the WhatsApp status log.
- **Console:** wallet balances, statements, top-ups, the rate table and licence fields appear in console v1 (read-only) and v2 (actions).

## 11. Tests

- **Wallet:** the onboarding prepayment activates the licence; the debit on the 1st posts in advance; a negative balance starts grace, then hold; a top-up or sweep ends them automatically.
- **Licensed units:** unit 21 on a 20-unit licence is accepted; the debit on the 1st is never below the licensed count; the month-end true-up bills a unit added mid-month once; removing and re-adding units around the 1st gains nothing; the notice is sent when the licence is first exceeded; the console flag shows after 2 months.
- **Sweep amounts:** capped at the cap; zero once the target is reached; partial when close to the target; zero on the flat basis.
- **Sweep payments:** pending credit, then confirmed on success and cancelled on failure; never taken from levies in a rental payment; never from offline payments.
- **Rentals:** the percentage of rent per rent payment, with the minimum applied; offline rent fees debited at month end.
- **WhatsApp metering:** usage per category matches the status log; rate changes apply from their effective date.
- **Statements:** the statement reconciles opening to closing; the VAT invoice equals the charges × VAT.
- **Separation:** test and live wallets never mix; staging is never swept in live mode.
- **Ledger integrity:** no edit or delete of wallet entries; adjustments need the Master and a reason.
- **Client visibility:** residents and renters never see an ESTAVO line or face lockout over the fee.

## 12. Open points for Gabriel

1. Real prices: unit price, minimum monthly charge, rent percentage and minimum, onboarding fee, WhatsApp margin.
2. Prepaid months at onboarding (default 2) and the grace period on an empty wallet (default 7 days).
3. The billable unit rule: units occupied on the 1st (default), or all declared units.
4. Accountant check: VAT timing on prepayments, and whether sweep credits need a receipt to the client.
