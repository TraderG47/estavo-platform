# Phase 4 billing (spec §2, §8)

**Billing is OFF until go-live.** Estate Settings → *Monthly billing and suspension enabled*
(`billing_enabled`, default off) gates the monthly invoice job, the suspension job, the
account reminders and the LAWMA process. The notifications master switch separately holds
back every message (including the Estate Administrator's LAWMA emails). Go-live needs two-factor
enforced for System Users and Gabriel's approval (see `roles.md`).

## One-off setup per estate
`estate_ops.billing.setup.setup_billing(company)` (Estate Administrator / System Manager) creates the
**LAWMA Fees Payable** liability account, the Items (*Monthly estate dues*, *LAWMA Fee*, *Access Code
Service*, *Fine*; re-running repairs a missing income account) and seeds **Estate Settings → Default monthly charges**: dues ₦15,000 Standalone and
Terrace unit / ₦10,000 Flat; LAWMA ₦7,000; access code ₦1,000 (Kingsbay now runs it at ₦0, see below). All editable. A Unit's own
**Charge Settings** (fee, billed to, amount override, "not charged", reason; who/when stamped)
override them for that unit only.

## Monthly job (the 1st, 00:00)
`billing.monthly.generate_monthly_invoices`: per unit, **two invoices** per billed party:
*Estate* (dues + access code) and *LAWMA* (its own, a pass-through posted to the liability
account). Posted on the 1st, **due the 1st of the next month**, whole calendar month, never
pro-rated, safe to re-run. Units with no payer are listed in the **Billing Run** exceptions.
Not ERPNext Subscription.

## Status, suspension, reactivation
`utils/account_status.py`: per Unit, calendar months, LAWMA excluded. Unpaid and due
(`due_date <= today`) charges count by distinct due month; `late_after_months` (Kingsbay: 1)
months = **Suspended** (January's bill unpaid on 1 February). Only the Customer that owes counts: a landlord's owner-billed arrears
never suspend a tenant; an owner-occupier's single account counts everything.
The job at 00:30 on the 1st opens a **Unit Suspension**: all the unit's active access codes are
cancelled ("Account on hold", never restored), new codes refused, Primary Resident told.
Billing continues. Services return when payments since the suspension reach
`reactivation_min_percent` (Kingsbay: 100%) of the balance owed then; no late fee; the rule is not
re-applied until the next 1st. Unallocated payments are applied oldest-first to estate charges,
then LAWMA; a payment for a specific invoice settles that invoice.

## Reminders (daily, if billing and the master switch are on)
Pre-due (first day of the last week and the last day of the month, if credit won't cover what
falls due), overdue (days in `overdue_reminder_days`, default 1 and 15, plus the first day of the
last week: months owed, what will be withdrawn, the date), suspended and restored notices.
Overdue reminders go to units in Grace only, so at a threshold of 1 the pre-due reminder is the
warning before suspension.

## LAWMA (daily 08:00)
Defaulter = unpaid LAWMA invoice on its due date. The 1st: list to the Estate Administrator(s) only;
days 1 to 7: a reminder a day to each defaulter; days 2 to 7: "paid since" emails; the 8th:
final list. Never contacts LAWMA. Report: **LAWMA Defaulters** (Estate Administrator only).

## Levy Run
Desk → Levy Run → *Run levy*: one invoice per matching unit (all / block / unit type), billed to
the Unit's owner by default; an owner of three units is billed three times.

Escalation to the landlord goes to the **Unit's** owner contact. Unit addresses read "House 5",
"House 17, Unit 2", "House 18, Flat 2" (`utils/address.py`).


## The dues charge is called "Monthly estate dues"
The Item (and every line, text, report and doc) is **Monthly estate dues**, never "Estate dues", "security dues" or
"security service". It used to be the Item "Estate Dues"; the release renames it with Frappe's own rename, so every link
follows (default charges, unit charge settings, levy runs). Amounts: ₦15,000 Standalone / Terrace unit, ₦10,000 Flat.

## LAWMA on/off (Estate Settings > LAWMA enabled, System Manager only, per Company)
ON by default. **OFF** means, from the next job run:
* the monthly job raises no LAWMA invoice; no LAWMA defaulter list, reminders, manager updates or final list (the 08:00 job returns at once);
* the pay page has no "Pay LAWMA only"; pay ahead, "covers you to", credit-low and pre-due reminders use the monthly total **without LAWMA**
  (everything goes through `billing.monthly.fee_lines`, so there is one place that decides);
* WhatsApp/portal/email wording drops "(excluding LAWMA)" and the portal's "Waste/LAWMA" issue category; the LAWMA workspace cards and the
  LAWMA Defaulters report say "LAWMA is switched off" instead of showing numbers;
* nothing already booked changes. **Turning it back ON** bills LAWMA from the next monthly run; nothing is back-billed.
Approved WhatsApp templates cannot change their wording; see `whatsapp-templates.md` for the ones that still say "(excluding LAWMA)".

## Access-code charge at ₦0
The Access Code Service default charge can be set to ₦0 per unit type in Estate Settings > Default monthly charges (Kingsbay: ₦0 everywhere).
A zero-amount charge is never put on an invoice (`fee_lines` skips it), VAT settings are untouched, and raising the price again needs no code change.

## Owners with no number
A Contact can carry **Details incomplete** (Contact.estate_details_incomplete) while the office still has to add a phone or email. With no
number or email a notice is logged "Skipped" and nothing fails.

## Arrival month and access hold (5 Dec 2026)

* **Arrival grace** (`billing/arrival.py`, switch `enable_arrival_grace`): a household is not billed its recurring occupant
  charges for the calendar month it arrived in (the Primary Resident's "active from"). Listed in the run's exceptions as
  "Arrival grace".
* **Access hold:** a unit held on the 1st has no access-code line ("On access hold"). Lifting raises one full-month
  invoice dated that day if the month has none; the monthly run does not raise it again. See `access-codes.md`.
