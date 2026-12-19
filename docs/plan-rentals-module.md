# Rentals module: build plan (draft for Gabriel's review, 19 Dec 2026)

Plan only, nothing built yet. It is based on [`spec-rentals-module.md`](spec-rentals-module.md); its section 16 is the decision log I build to. Q-R1 and Q-R2 take their defaults: the exit certificate is **blocked** while money is owed, and there is **no part-period billing**.

## Where it sits in the queue
After the Paystack work in phase 3b (test button → no-subaccount test payments → test/live separation), and before the rest:

**3b → R1 … R6 → 4 → 5r → 6 → 7 → rental go-live → 2 (+ rentals WhatsApp) → 5 → 3a**

Why it goes there, and what moves:
- The rental tenant (rent-portal) needs this module in order to go live, so it goes before go-live (confirm: Q25).
- **Switch.** The `rentals` entitlement belongs to phase 5, which comes later. Until then the module is switched by a **Master-only flag** in Estate Settings, off by default. Phase 5 turns that flag into the signed entitlement with no data change.
- **WhatsApp.** The renter and owner commands and the 13 templates need phase 2, so they are built there (+2–3 d to phase 2). Until then rentals uses email and the portal.
- **Fee engine.** The shared fee engine (fee lines, VAT, fee-first allocation, `transaction_charge`, the monthly offline-fee statement, the payable accounts) is built in R3, and 3a reuses it. 3a shrinks by about 2–3 d.
- **Go-live date.** If go-live waits for R1–R6, the rental go-live estimate moves from 25 Feb – 19 Mar 2027 to about **25 Mar – 28 Apr 2027**.

## Phases and estimates

| # | Phase | Estimate |
|---|---|---|
| R1 | **Properties, owners, payee.** `Building Owner` rows (dated, shares add to 100% on every date, exactly one primary owner); one-unit buildings; the Unit fields and derived occupancy; the payee box (Paystack bank list, account-name lookup and staff confirmation, all through estavo-hooks); one payee subaccount per building **per environment** (on 3b step 3's storage); payee change with a reason, logged, applying only to later payments; the Master-only `rentals` flag. | 2.5–3.5 d |
| R2 | **Leases and documents.** `Lease` with renters (the lead renter is billed), guarantor, terms, the recorded-only deposit and fees; statuses; one active or reserved lease per unit per date; renewal as a new linked lease; date and frequency edits only with a reason, logged. `Lease Document`: typed, private, versioned (supersede, never overwrite), visible to its own parties in the portal; the "signed agreement before Active" rule (per-client switch); retention flags. | 3–4 d |
| R3 | **Rent schedule, invoicing, fee and VAT, payments.** `Rent Schedule` rows anchored to the lease start (29th/30th/31st handled), fee and VAT fixed on each row; the daily invoice job (idempotent, 12-month advance limit, rent, fee and VAT lines in mode 2, levies falling due in the period); the three fee modes; the configurable allocation order (default fee and VAT, then rent, then other charges); part payments; Overdue; late fees (off by default, flat or %, once or repeated up to a cap, waiver through approvals, no fee on late fees); offline rent owing the fee in modes 1 and 2 on the monthly statement. **Payments to several payees** (see conflict 2). | 5–7 d |
| R4 | **Rent reviews and quit notices.** `Rent Review` (notice period and period-boundary checks, suggested first valid date, accept or object, regeneration from the effective date with invoiced rows untouched, rent history); `Quit Notice` from either side (earliest date suggested, an earlier one warned but not blocked, no rows past the quit date, 30/7/1-day reminders, Holding over with alerts); the PDFs below with client-editable wording. | 3–4 d |
| R5 | **Move-out, settlement, exit certificate.** Move-out record (date, condition, keys); `Move-out Settlement` (outstanding rent, levies and late fees, deposit held, deductions, net; how the deposit was settled); `Exit Certificate` (unique number, QR to a public check page with no amounts, blocked while money is owed by default, or issued with the balance and a reason); lease → Ended, unit → Vacant the next day. | 2.5–3.5 d |
| R6 | **Reminders, reports, portal, roles.** Rent due, overdue, expiry and renewal reminders on the existing notice rules; renewal offer and accept (portal now, WhatsApp in phase 2); occupancy board, vacancy, occupancy rate with monthly snapshot, rent roll, arrears, upcoming expiries, notices and reviews; owner statement (portal and PDF); renter and owner portal views; role mapping onto the 1b roles and the self-dealing guards. | 3–4 d |
| (2) | **Rentals on WhatsApp**, inside phase 2: `RENT`, `AGREEMENT`, `ACCEPT`/`DECLINE`/`OBJECT`, `NOTICE`; owner `STATEMENT`/`UNITS`/`ARREARS`; the 13 templates. | +2–3 d to phase 2 |

Total R1–R6: **about 19.5–26 working days**, plus 2–3 d inside phase 2, minus 2–3 d from 3a.

## Doctypes

**Extended (existing):**
- **Building**: `owners` (child `Building Owner`); payee box (bank code, account number, resolved account name, confirmed by/on); per-environment payee subaccount status (shown; the codes live in estavo-hooks). On rental clients the existing `owner_customer` and owner contact fields become read-only mirrors of the primary owner, so current portal, billing and notice code keeps working.
- **Unit**: `lettable`, `bedrooms`, `description`, `asking_rent`, `asking_frequency`, `vacant_since`, an unavailability child (reason, from, to); a new derived `occupancy_status` (six values). `unit_type` already exists. The existing `status` (Occupied/Vacant) stays for estate billing and is derived from it: Occupied, Notice served and Holding over count as Occupied.
- **Customer**: a `landlord` flag (today a landlord is only implied by `owner_customer`).
- **Estate Settings**: a rentals section: the Master-only flag, renter label, lead days, grace days, late-fee rule, allocation order, quit and review notice periods, reminder schedules, the activation rule, retention years, notice wording templates.
- **Sales Invoice** (custom fields): `lease`, `rent_schedule`, `period_start`, `period_end`.
- **Approval Request**: new action types (late-fee waiver, rent write-off), on the existing threshold rules.

**New:** `Lease`, `Lease Renter` (child), `Lease Document`, `Lease Change Log`, `Rent Schedule`, `Rent Review`, `Quit Notice`, `Move-out Settlement`, `Move-out Deduction` (child), `Exit Certificate`, `Building Owner` (child), `Building Payee Change`, `Unit Unavailability` (child), `Occupancy Snapshot`, `Offline Fee Agreement` (mode 3: agreed amount, period, reference), `ESTAVO Fee Statement` (shared with 3a).

**Not reused:** the estate `Move Out Request` (landlord clearance, gate departure) stays as it is. On an estate client with rentals and gates on, the rentals move-out links to it (conflict 5). `Infraction` (fines) is not used for late fees.

## PDF templates (client letterhead)
1. Rent invoice: the Sales Invoice print format with unit, period, and fee and VAT lines in mode 2.
2. Rent Review Notice.
3. Notice to Quit.
4. Notice of Intention to Quit: the acknowledgement of the renter's own notice.
5. Move-out Settlement Statement.
6. Certificate of Exit: number and QR verification link.
7. Owner Statement.

The letterhead is the company's Frappe Letter Head until phase 4's per-site branding. The notice wording (2–4) is a client-editable template with lawyer-to-review defaults.

## Conflicts with what's built or specified
1. **Ownership level (open question).** Estates hold owners **per unit** today: `Unit.owner_customer`, Unit Ownership History, Ownership Change Request, the landlord portal by unit. Rentals decision 7 says building level only.
   - On rental clients there's no conflict: Building Owner is the source, and the unit fields mirror the primary owner.
   - On an **estate client with rentals**, each separately owned flat would have to become its own one-unit building, which breaks the estate's block and building layout. Q21.
2. **One payee per transaction (open question).** Phase 3 initialises each payment with **one subaccount per client**. Rentals has **one payee per building**, and an invoice mixes rent (to the building's payee), service charge and levies (to the client), and the fee and VAT (to Flexsource).
   - A single Paystack transaction then needs Paystack's **dynamic multi-split** (`split` with a flat share per subaccount) instead of `subaccount` plus `transaction_charge`.
   - Or each session covers one payee only, and rent never shares an invoice with levies.
   - I recommend the multi-split, subject to Paystack confirming it works with our bearer and fee set-up (added to the Paystack questions, Q8). estavo-hooks then stores subaccounts per (client, payee, environment) and checks an event's split against the tenant's payees. Q22.
3. **3a fee mechanics (open question).** The two fee models fit one engine:
   - the rentals fee is the Technology Service Fee with **rent as the only counted charge** (3a's per-charge inclusion);
   - mode 2 (added on top) is 3a's fee line;
   - mode 1 (deducted from rent) is new: no line, the fee and VAT taken by the split;
   - mode 3 (landlord pays offline) bills and splits nothing and adds **nothing to the monthly statement**, where 3a would put offline payments.

   Where the rate and mode live: 3a puts the fee in the **signed licence**. "Per client" (decision 3) fits that, and keeps the rate out of the client staff's reach.

   Mapping to the licence method: mode 3 ≈ company-paid (estavo-hooks already refuses a per-payment fee for company-paid), and modes 1/2 ≈ resident-paid. I propose making that mapping a rule. Q23.
4. **VAT on the fee (open question).** 3a has no VAT. Rentals adds VAT at a platform rate (default 7.5%), with the fee and VAT both going to Flexsource.
   - Proposal: the rate lives in `ops/platform.yaml` and is carried in the signed licence. It applies to the estate Technology Service Fee too, since it's the same Flexsource service. The client's books get a second payable, "VAT on ESTAVO fee – Flexsource", cleared by the split like the fee.
   - This is separate from the existing VAT on **Paystack's** fee in the payer surcharge (`fees.py`). Q24.
5. **Move-out overlap.** The estate Move Out Request does landlord clearance and gate departure; the rentals move-out does settlement, deposit and certificate. They are kept separate, and linked when gates are on (rental clients have gates hidden by 5r).
6. **Unit status.** The new six-value occupancy sits beside the estate's Occupied/Vacant, which drives vacant charges. Reserved and Unavailable count as Vacant for estate billing. Minor; it's my default.
7. **Phase order.** Rentals needs a switch (phase 5) and the fee engine (3a), which both come later. That's handled as above: the Master-only flag now, and the engine built in R3.
8. **WhatsApp before go-live.** Rentals' WhatsApp parts follow Q9: email and portal at launch unless phase 2 comes first.
