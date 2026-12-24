# ESTAVO Rent module: direct management of rented properties

> **24 Dec 2026: the module is now called the Rent module** (the feature key stays `rentals`). **Section 17 wins where it differs from earlier sections.** The fee side stays as the licence wallet spec defines it (its section 9): no ESTAVO fee or VAT line on any renter's invoice.

Status: design, 19 Dec 2026, updated with Gabriel's decisions (section 16). For estavo-platform (new clients only, not Kingsbay). This is the "rent billing spec to follow" from the multi-tenancy spec (section 6). It builds on phase 5r (`service_enabled`), phase 5 (entitlements and switches), phase 3/3a (Paystack split, Technology Service Fee) and phase 2 (WhatsApp per client).

**Words used here.** "Client" means an ESTAVO customer site (a "tenant" elsewhere in the platform spec). "Renter" means the person renting a unit. In the UI the renter label is configurable (default "Tenant"); in code it is always `renter`, so it never collides with the platform's tenant.

---

## 1. What the module does

For each client that has it enabled:
- properties (buildings) with one or more owners, and their units;
- rent agreements (leases): parties, rent, frequency, terms, uploaded documents;
- a rent schedule per lease: what is due, when, and whether it is invoiced and paid;
- invoices for rent plus any other charges that apply (service charge, garbage collection, road maintenance levy and so on), through the existing invoice, WhatsApp and Paystack flow;
- due and lapse tracking, reminders and arrears;
- rent increases during a tenancy, from notice to effective date;
- quit notices, move-out settlement and an auto-generated exit certificate;
- vacancy and occupancy for every declared unit;
- the ESTAVO fee, as a percentage of rent or settled offline by the landlord.

## 2. Enabling it

- The module is a feature called `rentals` in the phase 5 entitlement model: the Master entitles it, it's **off by default**, and it's switched on per client.
- It's on by default for clients with `tenant_type = rental` once entitled. It can also be enabled for an `estate` client that manages rented units; estate levies still apply to those units.
- Disabling the module hides it but never deletes leases, schedules, notices or documents. Invoices already issued stay valid.

## 3. Properties, owners and units

**Ownership is always held at building level.** If a landlord who owns only one unit (for example one flat in a block) wants the service, that unit is registered as its own **building with one unit**. Units never have owners of their own.

**Property** is the existing Building, extended with:
- **Owners child table** (`Building Owner`). Each row holds the owner party (Customer, flagged landlord), share %, role (`primary` / `co-owner`), start date and end date.
  - Every building has at least one owner.
  - The shares of the owners active on any date add up to 100%.
  - Exactly one owner is the **primary owner**, who receives the owner notices.
  - A single owner is one row at 100%.
- **Ownership changes are dated rows, never edits**, so the full history of who owned what share and when is kept.
- **Payee (section 7).**

**Unit** is the existing Unit, extended with these fields: lettable, unit type, bedrooms, description, asking rent and asking frequency.
- **Occupancy status** is derived, never typed in:
  - `Vacant`;
  - `Occupied`: an active lease covers today;
  - `Reserved`: a signed lease starts later;
  - `Notice served`: an active lease with a quit notice running;
  - `Holding over`: the lease or quit date has passed with no move-out;
  - `Unavailable`: under maintenance, in owner use or not lettable, with a reason and dates.
- `vacant_since` records when the unit last became vacant.

## 4. Rent agreements (leases)

**Lease** doctype.
- **Parties:**
  - the unit;
  - one or more renters (the first is the **lead renter**, who is billed and is the billing Customer);
  - optional guarantor details;
  - the owners, taken from the building.
- **Terms:**
  - start date and end date;
  - **rent frequency: monthly or yearly**, always paid in advance;
  - the rent amount per period;
  - invoice lead days (defaults: 7 for monthly, 30 for yearly);
  - grace days after the due date;
  - the late fee (section 6);
  - renewal terms (automatic renewal off by default).
- **Advance limit:** one invoice never covers more than 12 months of rent. Monthly rent is billed one month at a time, and yearly rent one year at a time.
- **Recorded only, never billed:**
  - the caution deposit (amount, date received, who holds it);
  - agency and legal fees.

  These are settled outside ESTAVO. The deposit is kept on the lease so that the move-out settlement includes it (section 10).
- **Recurring charges on the lease:**
  - service charge;
  - any levy that applies to the unit (garbage collection, road maintenance and so on).

  These come from the existing charge and levy model, with the same per-unit overrides and the same approval rules for levy definitions.
- **Status:**
  - `Draft`
  - `Active`
  - `Expiring`
  - `Notice served`
  - `Renewed`: a new linked lease continues it
  - `Expired`: ended with no renewal and no move-out; the unit goes to `Holding over`
  - `Ended`: move-out completed

  Only one active or reserved lease is allowed per unit on any date.
- **Renewal** creates a new linked lease, so each term stays exactly as it was signed.
- **Edits after activation:** dates and frequency can be changed only with a reason, and each change is logged. A rent change is always done through a rent review (section 9), never by editing the lease.

## 5. Documents

- **Uploads against a lease:** the signed agreement, renter IDs, the guarantor form, the deposit receipt, notices, the exit certificate, and other files. Each records its type, signed date, who uploaded it and when.
- **Generated documents** are stored the same way: rent review notices, quit notices, the move-out statement and the exit certificate (sections 9 and 10).
- **Access:**
  - All documents are **private**.
  - The client's staff with the right role can see them.
  - Each party sees their own through the portal: the renter sees their lease, and owners see the leases on their buildings.
- **Versions:** an upload of the same type supersedes the earlier one but never overwrites it.
- **Activation rule:** a lease can't become `Active` without a signed agreement uploaded. This is on by default and can be switched off per client.
- **WhatsApp `AGREEMENT`** sends the renter a short-lived signed link, never the file itself.
- **Retention:** documents are kept for the lease term plus the client's retention period (default: 6 years after the lease ends), then flagged for review. They are never deleted automatically.

## 6. Rent schedule, invoices and late fees

- **The schedule** is generated when a lease becomes Active or Reserved: one **Rent Schedule** row per period across the term.
  - Each row holds the period start and end, the due date, the rent, the ESTAVO fee and the VAT on it (section 8), and links to its invoice.
  - Row status: `Scheduled`, `Invoiced`, `Part paid`, `Paid`, `Overdue`, `Written off`.
- **Periods are anchored to the lease start date**, so no proration is needed. When a lease ends early, its future rows are stopped.
- **Invoicing job (daily).** For each row whose due date minus the lead days has arrived, it raises one Sales Invoice to the lead renter. The invoice lines are:
  - rent for the period (showing the unit and the period dates);
  - the ESTAVO fee and its VAT, when the fee mode is "added on top" (section 8);
  - recurring charges and levies that fall due in the same period.

  Levies on their own schedule (for example a monthly garbage fee on a yearly lease) keep their own invoices, as today. The invoice goes out through the existing notice flow with the pay link.
- **Payments** go through the existing Paystack path: pay link or DVA, then hooks, verify and post.
  - The allocation order is configurable. The default is oldest invoice first, and within an invoice the ESTAVO fee and VAT first, then rent, then other charges.
  - Part payments are allowed.
- **Overdue:** a row past its due date plus the grace days becomes `Overdue`.
- **Late fee:** configurable per client, **off by default**.
  - The type is either a flat amount or a % of the overdue rent.
  - It's applied once per overdue period after the grace days, or optionally repeated each month the rent stays unpaid, up to a cap.
  - It's raised as its own invoice line or invoice, never added silently to the rent.
  - Staff can waive it, and waivers follow the approval threshold.
  - The ESTAVO fee is **not** charged on late fees, since the fee base is rent only.

## 7. Payee and money flow

- Each building has **one payee**. The building has a **payee box** for the payee's bank details: bank (chosen from Paystack's bank list), account number, and account name (auto-filled by Paystack's account lookup, then confirmed by staff).
  - The payee is usually the primary owner, but it can be any account the owners nominate, including the client's own.
  - Saving the payee creates or updates that building's **Paystack subaccount** (in each environment, test and live).
  - Changing the payee needs a reason, is logged, and applies only to payments made after the change.
- Rent and any rent late fees are paid to the payee. The owners' shares are used only for **owner statements** (section 12), never to split money.
- Levies and service charges are paid to whichever party each charge names, as in the estate model.
- Deposits, agency fees and legal fees never pass through ESTAVO (section 4).

## 8. ESTAVO fee and VAT

> **REPLACED on 21 Dec by [`spec-licence-wallet.md`](spec-licence-wallet.md), section 9**: rentals use the same licence wallet (basis `percent_of_rent`, swept from each online rent payment; a landlord paying a negotiated fee offline uses the `flat` basis). Fee modes 1 and 2 are dropped, no ESTAVO fee or VAT line ever appears on a renter's invoice, and Q43 is answered. The text below is kept for the record.

- **The rate is set per client**: a percentage of rent. There's no override per building or per lease.
- **Base:** the rent line only. Each rent period carries its own fee, so monthly rent incurs a fee every month and yearly rent a fee each year it's paid. Levies, service charges, late fees and deposits are excluded.
- **VAT is charged on the ESTAVO fee** at a rate configured on the platform (default 7.5%). It's shown as its own line or amount. The fee and the VAT together go to Flexsource.
- **Three fee modes, set per client:**
  1. **Deducted from rent.** The renter's invoice shows only the rent. Paystack's split sends the fee plus VAT to Flexsource as `transaction_charge`, and the rest goes to the payee. Owner statements show rent received, minus the fee and VAT, giving the net amount.
  2. **Added on top.** The invoice carries "ESTAVO service fee (x% of rent)" and "VAT on ESTAVO service fee", paid by the renter. The split sends both to Flexsource and the rent to the payee.
  3. **Paid by the landlord offline.** Flexsource and the landlord or client agree a fee and it's paid outside ESTAVO. Record the agreed amount, period and reference on the client.
     - No ESTAVO fee or VAT is billed to renters.
     - No fee is taken from the split: `transaction_charge` is 0, so the whole payment goes to the payee.
     - Nothing goes on the client's monthly fee statement.
- **Fixed at generation:** the fee and VAT are set on each schedule row when the row is generated. A later change of rate or mode never alters rows already invoiced.
- **Offline payments:** rent paid offline, by cash or transfer recorded by staff, still owes the fee in modes 1 and 2. It goes on the client's monthly fee statement (the 3a mechanics). It never does in mode 3.

## 9. Rent increases during a tenancy (rent review)

A rent change is never an edit to the lease. It's a **Rent Review** record on the lease:
- **What it records:**
  - the current rent and the new rent (amount or %);
  - the reason;
  - the notice date;
  - the **effective date**;
  - who issued it;
  - its status.
- **Status flow:** `Draft` → `Notice served` → `Accepted` / `Objected` → `Effective`, or `Withdrawn`.
- **Rules:**
  - The effective date must be on or after the notice date plus the client's **rent review notice period** (default 3 months for yearly tenancies and 1 month for monthly).
  - It must fall on a period boundary: the start of a rent period, normally the next renewal date for yearly rent. The system suggests the first valid boundary.
- **Notice:**
  - Serving the review generates a **Rent Review Notice** document (PDF, with the client's letterhead) showing the old rent, the new rent, the effective date and the reason.
  - The notice is sent to the renter by WhatsApp and email, with a link.
  - The renter can reply `ACCEPT` or `OBJECT` on WhatsApp or in the portal.
  - An objection alerts staff and the primary owner. Staff then confirm, revise (which makes a new review) or withdraw.
- **On the effective date,** every schedule row from that date on is regenerated at the new rent, with the fee and VAT recalculated. Rows already invoiced never change.
- **History:** the lease shows a rent history, with each amount, effective date and notice document.
- **At renewal,** the new term's rent can come from an accepted review, or be set directly on the renewal lease.

## 10. Leaving: quit notices, move-out and the exit certificate

**Quit notice**, a record on the lease. Either side can give notice: the landlord or client to the renter, or the renter to the landlord or client.
- **It records:**
  - who gave notice;
  - the date served and how (WhatsApp, email, hand delivery, post);
  - the reason;
  - the **quit date**, the day the renter must have left;
  - its status: `Draft`, `Served`, `Acknowledged`, `Withdrawn`, `Completed`, `Holding over`.
- **The quit date** is at least the date served plus the client's **quit notice period** for the tenancy's frequency. The defaults are 1 month for monthly tenancies and 6 months for yearly tenancies (section 14). The system suggests the earliest valid date and warns, without blocking, if staff pick an earlier one.
- **The notice document:** serving generates a **Notice to Quit** PDF (letterhead, parties, unit, quit date, reason, legal wording set in client settings) and sends it by WhatsApp and email. A renter's own notice generates a **Notice of Intention to Quit** acknowledgement instead.
- **While notice runs:**
  - the lease and the unit show `Notice served`;
  - no rent rows are generated past the quit date (the last period is shortened only if the client allows part-period billing, which is off by default);
  - reminders go out to the renter and staff at 30, 7 and 1 days before the quit date.
- **If the quit date passes without a move-out,** the unit goes to `Holding over`, and staff and the primary owner are alerted. Any further legal steps (such as the owner's notice to recover possession) are recorded as documents on the lease; ESTAVO doesn't automate them.

**Move-out.** Staff record the move-out date, the condition notes and the keys returned. ESTAVO then produces a **move-out settlement statement**:
- outstanding rent, levies and late fees;
- the deposit held (as recorded);
- agreed deductions (damage, unpaid utilities) with notes;
- the net amount owed by the renter or refundable to them.

The deposit refund itself is settled offline by whoever holds the deposit. Staff record how it was settled.

**Exit certificate.** When the move-out is recorded and the settlement is marked settled, the system automatically generates a **Certificate of Exit** (PDF, letterhead) issued to the renter. It states the unit, the tenancy dates, the move-out date and the settlement status.
- It has a unique number and a QR or verification link to a public page that confirms only that the certificate is genuine (number, name, unit, dates). The page never shows amounts.
- It's sent to the renter by WhatsApp and email, and stored with the lease documents.
- If money is still owed, staff choose one of two options (default: block):
  - **block** the certificate until the balance is cleared;
  - **issue** it marked "outstanding balance: ₦x", with a reason recorded.
- After move-out the lease is `Ended`, and the unit becomes `Vacant` from the next day.

## 11. Reminders, expiry and renewal

All of these are client settings, and they use the existing notice rules (opt-in, quiet hours, licence hold):
- **Rent due:** a notice when the invoice is raised, then reminders before the due date (yearly: 14, 7 and 1 days; monthly: 3 and 1 days) and on the due date.
- **Overdue:** when grace ends, then weekly up to a maximum count.
- **Lease expiry:** to the renter and the primary owner at 90, 60 and 30 days for yearly leases (14 and 7 days for monthly), with a staff task to decide on renewal.
- **Renewal offer:** staff send the terms, the renter replies `ACCEPT` or `DECLINE`, and an acceptance creates the renewal lease as a Draft for staff to confirm. A decline prompts staff to start a quit notice or a move-out.

## 12. Vacancy, occupancy and reports

- **Occupancy board:** every unit with its status, renter, lease end or quit date, rent, and days vacant.
- **Vacancy report:** vacant units, days vacant, asking rent, and an estimate of lost rent.
- **Occupancy rate** per building and per client, with a monthly snapshot.
- **Rent roll:** each lease with its rent, frequency, next due date and end date.
- **Arrears report:** grouped by renter, age band and amount.
- **Lease expiry, quit notices and rent reviews:** the upcoming ones with their dates and statuses.
- **Owner statement** (monthly and on demand, per owner):
  - rent invoiced and received for their buildings;
  - their share;
  - the ESTAVO fee and VAT, if deducted (mode 1);
  - the deposits recorded;
  - the net amount.

  It's available in the owner portal and by WhatsApp `STATEMENT`.

## 13. WhatsApp, portal and roles

- **Renter commands:**
  - `BALANCE`, `PAY`, `STATEMENT` and `REPORT`, as today;
  - `RENT`: the next due date and amount, and the lease end or quit date;
  - `AGREEMENT`;
  - `ACCEPT` / `DECLINE`: for a renewal offer;
  - `ACCEPT` / `OBJECT`: for a rent review;
  - `NOTICE`: the renter starts their own notice of intention to quit, which staff confirm.
- **Owner commands:** `STATEMENT`, `UNITS`, `ARREARS` (names and amounts only).
- **Templates** (added to the rental set):
  - rent invoice;
  - rent due;
  - rent overdue;
  - late fee applied;
  - lease expiry;
  - renewal offer;
  - rent review notice;
  - quit notice served;
  - quit reminder;
  - move-out settlement;
  - exit certificate;
  - payment receipt;
  - owner statement ready.
- **Portal:**
  - the renter sees their lease, schedule, invoices, receipts, notices and documents, and can pay;
  - owners get a read-only view of their buildings, occupancy, leases, statements and documents.
- **Roles** (mapped onto the 1b set):

| Role | What it covers |
|---|---|
| Estate Administrator and Estate Office | Properties, units, leases, documents, rent reviews, quit notices, move-outs |
| Finance Office | Invoices, payments, late fees, settlements, statements |
| Estate President | Approvals above the thresholds: waivers, write-offs, levy definitions |
| Landlord | The owner portal |
| Resident | The renter portal |
| Auditor | Read-only access |

  The self-dealing guards apply: staff can't act on leases where they are the renter or an owner.

## 14. Legal defaults (suggested; confirm with a lawyer before the first client goes live)

These are all client settings. The values below are the suggested defaults, in line with Lagos State's tenancy law as commonly applied:
- **Rent in advance:** at most 12 months in one invoice. Monthly and yearly are the only frequencies.
- **Quit notice period:** monthly tenancy, 1 month; yearly tenancy, 6 months.
- **Rent review notice period:** monthly tenancy, 1 month; yearly tenancy, 3 months, taking effect at the next renewal date.
- **Notice wording** on the Notice to Quit and the Rent Review Notice is a client-editable template. The defaults are to be reviewed by a lawyer.

ESTAVO records and warns, but does not decide legal questions. Possession proceedings stay outside the system.

## 15. Tests

The test suite must cover:
- shares adding up to 100% on every date, with exactly one primary owner;
- a single-unit owner registered as a one-unit building;
- no overlapping leases;
- schedule generation for monthly and yearly leases, including starts on the 29th, 30th and 31st;
- the invoice job, run twice in a day, raising each row only once;
- the 12-month advance limit;
- each of the three fee modes giving the right invoice lines, VAT, split amounts and owner statement, with mode 3 billing nothing and splitting nothing;
- late fees: off by default, flat and %, once and repeated with the cap, and a waiver going through approval;
- a rent review: the effective date checked against the notice period and a period boundary, regeneration from the effective date, invoiced rows untouched, and the accept and object flows;
- a quit notice from each side: earliest-date suggestion, the warning, no rows generated past the quit date, Holding over;
- the move-out settlement, including the recorded deposit;
- the exit certificate: blocked while a balance is owed, or issued with the note; the verification page showing no amounts;
- a payee change creating a subaccount and applying only to later payments;
- documents visible only to their parties;
- disabling the module keeping all data;
- a client with the module off seeing none of it.

## 16. Decisions (Gabriel, 19 Dec 2026)

1. **Co-owner payouts:** one payee per building, entered in a payee box (bank, account number, verified account name). Shares are used only for statements.
2. **Fee base:** rent only, charged on each period paid, monthly or yearly. A third mode lets the landlord pay a negotiated fee offline; then nothing is billed to renters and no fee is split.
3. **Fee settings:** per client only.
4. **VAT on the ESTAVO fee:** yes.
5. **Caution deposit:** handled offline, recorded in ESTAVO, and included in the move-out settlement.
6. **Agency and legal fees:** settled outside ESTAVO, recorded only.
7. **Ownership:** building level only. A single-unit owner's unit becomes a one-unit building.
8. **Lease terms:** flexible, monthly or yearly, in advance, never more than 1 year in advance.
9. **Late fee:** configurable, off by default.
10. **Legal limits:** suggested defaults in section 14, to be confirmed by a lawyer.
11. **Added:** quit notices with a configurable notice period and an auto-generated exit certificate (section 10); rent increases during a tenancy, from notice to effective date (section 9).

Still open:
- **Q-R1:** if money is owed at move-out, the exit certificate is blocked (default) or issued marked with the balance.
- **Q-R2:** whether the last period may be shortened (part-period billing) when a quit date falls mid-period. Default: no.

---

## 17. Additions, 24 Dec 2026 (Gabriel)

### 17.1 Name and scope
- The module is the **Rent module** (feature key stays `rentals`). It's enabled for clients deployed for the rental use case (`tenant_type = rental`), and optionally for estate clients.

### 17.2 Rent frequencies
- Rent can be billed **monthly, quarterly, half-yearly or yearly**, always in advance. Each client chooses which frequencies it offers (default: quarterly, half-yearly, yearly).
- The 12-month advance limit stays: one invoice never covers more than 12 months.
- Invoice lead days default by frequency: monthly 7, quarterly 14, half-yearly 21, yearly 30.
- **A receipt is issued automatically for every payment,** online or recorded offline. It's a PDF on the client's letterhead, sent by email and WhatsApp, and kept in the renter's portal.

### 17.3 Tenant registration page (self-service, with NIN verification)
- **An invitation, not an open form.** Staff invite a prospective renter for a specific unit. The renter gets a one-time link by WhatsApp or email, valid for 7 days, to a registration page. No public sign-up.
- **What the renter provides:**
  - full name as on their ID, date of birth, phone (confirmed by an OTP), email;
  - **NIN** (11 digits);
  - current or last address, and how long they lived there;
  - the **landlord or agent at the last address:** name and phone;
  - occupation and employer or business, with a work address;
  - emergency contact or next of kin: name, relationship, phone;
  - guarantor (optional, if the client requires one): name, phone, address, occupation;
  - number of adults and children who will live in the unit;
  - **photo ID upload:** one of a driver's licence, international passport, voter's card or NIN slip, front and back where relevant, plus an optional selfie;
  - consent checkboxes (17.4).
- **NIN verification** goes through a **licensed verification provider** (for example Youverify, Prembly/IdentityPass, Dojah or Korapay), chosen in config and swappable, never hard-coded:
  - Every check needs the renter's **explicit consent**, which is recorded. Providers require a consent flag on each check, and NIMC's NINAuth system is consent-based.
  - The check matches the NIN against the **name and date of birth** entered. The result is Match, Partial match or No match, and it's shown to staff.
  - Stored: the result, the provider's reference, the date and the matched name. **The NIN itself is masked**, with only the last 4 digits shown. **The photo the provider returns is never stored.**
  - The cost of each check is metered to the client's prepaid credit, like WhatsApp, at the provider's rate plus a margin.
  - If the provider is down, the registration is saved as "NIN check pending" and retried. It's never auto-approved.
- **Review flow:** the record moves from `Submitted` to `Under review` (staff check the ID upload and the NIN result, and optionally call the previous landlord), then to `Approved` or `Rejected`, with a reason. Approval can require the primary owner's agreement (a client setting). Approval creates the renter, ready for a lease (section 4).
- Staff can also enter a registration on the renter's behalf, but the renter still gives consent through their own OTP-confirmed link.

### 17.4 Data protection (Nigeria Data Protection Act 2023)
- **A privacy notice on the registration page:** who the data controller is (the client), with Flexsource as processor; the purpose (tenancy vetting and management); what's collected; how long it's kept; who it's shared with (the verification provider only); and the renter's rights.
- **Separate consents,** each recorded with its time, IP address and version: (a) processing for tenancy; (b) NIN verification by the named provider; (c) contacting the previous landlord and the guarantor.
- **Minimum data:** collect only the fields above, and nothing optional unless the client turns it on.
- **ID images and documents:**
  - stored as private files, visible only to the client's staff roles with a need and to the renter;
  - never sent by WhatsApp;
  - every view is logged.
- **Retention:**
  - rejected applications are deleted 90 days after the decision;
  - approved renters' ID images are deleted 12 months after the lease ends, unless a dispute is open;
  - verification results are kept with the lease records.
- **Flexsource's role:** it's the processor, and needs a processing agreement in each client's contract. Flexsource does a short data protection impact assessment for the platform itself before the first live client.

### 17.5 Reminders to landlords and renters
- Every reminder in section 11 goes to **both the renter and the building's owners** (primary owner always; co-owners if they opt in). Each message is worded for its audience.
- **Channels:** email, plus WhatsApp as a pointer to the message board (17.6), within the opt-in rules.
- **Owners also get:** rent due soon, rent paid, rent overdue, lease expiring, and quit notice served.

### 17.6 Notices through the message board (open and acceptance tracking)
- Quit notices, rent review notices, renewal offers, move-out settlements and exit certificates are delivered through the **message board**: the secure portal notice with a personal link, WhatsApp and email pointers, and a read tracker, as built for Kingsbay announcements.
  - **Kingsbay's announcements feature is in the old repo.** It needs porting into estavo-platform as a shared component (announcements plus notices); it isn't rebuilt from scratch.
- **Each notice records:**
  - when it was sent, and by which channels;
  - **when it was first opened** (through the personal link, after the renter signs in or confirms by OTP);
  - **when it was acknowledged** (the "I have received this notice" button);
  - for rent reviews and renewal offers, **Accept / Object / Decline**, with the time.
- **If a notice isn't opened within N days** (default 3), staff are alerted and the pointer is sent again. Staff can also record service by hand delivery or post, with a scan of the signed copy.
- **Scheduling:** the landlord or operator writes the notice, picks a send date, and the system sends it on that date. Notice periods (section 14) are checked against the scheduled date.
- **Legal note:** a portal opening or acknowledgement is strong evidence of receipt, but it only counts as legal service if the **tenancy agreement includes a clause agreeing to electronic service of notices.** Add that clause to the client's agreement template, and keep hand-delivery service as the fallback. The clause and its wording are the client's responsibility (17.8 item 3).

### 17.7 Changes to earlier sections
- **Section 4:** frequency is now as in 17.2. Lease activation needs an **Approved registration** (17.3) for each renter, in addition to the signed agreement.
- **Sections 9 and 10:** notices are delivered through the message board (17.6).
- **Section 11:** reminders go to owners too (17.5).
- **Section 13:** templates are added for the registration invitation, the registration outcome, the receipt, and the message-board pointers for each notice type.
- **New tests:**
  - an invitation link works once and expires;
  - the OTP confirms the phone;
  - NIN check results: match, partial, no match, and provider down;
  - consent is required before a check;
  - the NIN is masked in every view;
  - the provider's photo is never stored;
  - ID images are visible only to the right roles, and every view is logged;
  - retention deletes on schedule;
  - quarterly and half-yearly schedules;
  - a receipt for each payment;
  - an owner copy of each reminder;
  - notice open, acknowledgement and acceptance timestamps;
  - the unopened alert after N days;
  - a scheduled send on the right date;
  - the notice period checked against the scheduled date.

### 17.8 Decisions (Gabriel, 24 Dec 2026)
1. **Guarantor:** required by default. A client can switch it off.
2. **Owner approval of applicants:** on by default. After staff review, the primary owner approves or rejects in the owner portal or on WhatsApp, and the lease can't proceed without that approval. A client can switch it off.
3. **Legal documents are handled offline.** The client and its lawyer vet the tenancy agreement, the notice wording (Notice to Quit, Rent Review Notice and the rest), the electronic-service clause and the privacy notice outside ESTAVO. **ESTAVO assumes every document and template a client uploads or sends has already been vetted or issued by the client's lawyer.** ESTAVO doesn't review legal content and doesn't block on legal checks. It enforces only the configured notice periods and keeps the delivery and acknowledgement records. The client terms of service say the client is responsible for the legal content of its documents. The earlier "confirm with a lawyer before go-live" notes in sections 14 and 17.6 are replaced by this rule: they are now client responsibilities, not ESTAVO steps.
4. **Verification provider:** still open (Q). Build against a provider interface with a test-mode provider. Price comparison, Dec 2026:
   - **Monnify:** ₦60 per NIN check, published price;
   - **Ninja:** ₦100 per NIN lookup, published price;
   - **Dojah:** from about $0.04–0.06 per call (roughly ₦60–90), with the exact NIN rate shown after sign-up;
   - **Prembly:** from $0.50 per check;
   - **Youverify and Korapay:** no published prices; contact sales.

   Suggested: Monnify first, Dojah as the alternative.
