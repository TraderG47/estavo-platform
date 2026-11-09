# Phase 4 billing (spec §2, §8)

**Billing is OFF until go-live.** Estate Settings → *Monthly billing and suspension enabled*
(`billing_enabled`, default off) gates the monthly invoice job, the suspension job, the
account reminders and the LAWMA process. The notifications master switch separately holds
back every message (including the Estate Manager's LAWMA emails). Go-live needs two-factor
enforced for System Users and Gabriel's approval (see `roles.md`).

## One-off setup per estate
`estate_ops.billing.setup.setup_billing(company)` (Estate Manager / System Manager) creates the
**LAWMA Fees Payable** liability account, the Items (*Estate Dues*, *LAWMA Fee*, *Access Code
Service*, *Fine*; re-running repairs a missing income account) and seeds **Estate Settings → Default monthly charges**: dues ₦15,000 Standalone and
Terrace unit / ₦10,000 Flat; LAWMA ₦7,000; access code ₦1,000. All editable. A Unit's own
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
(`due_date <= today`) charges count by distinct due month; **3 months = Suspended** (January's
bill unpaid on 1 April). Only the Customer that owes counts: a landlord's owner-billed arrears
never suspend a tenant; an owner-occupier's single account counts everything.
The job at 00:30 on the 1st opens a **Unit Suspension**: all the unit's active access codes are
cancelled ("Account on hold", never restored), new codes refused, Primary Resident told.
Billing continues. Services return when payments since the suspension reach
`reactivation_min_percent` (50%) of the balance owed then; no late fee; the rule is not
re-applied until the next 1st. Unallocated payments are applied oldest-first to estate charges,
then LAWMA; a payment for a specific invoice settles that invoice.

## Reminders (daily, if billing and the master switch are on)
Pre-due (first day of the last week and the last day of the month, if credit won't cover what
falls due), overdue (days in `overdue_reminder_days`, default 1 and 15, plus the first day of the
last week: months owed, what will be withdrawn, the date), suspended and restored notices.

## LAWMA (daily 08:00)
Defaulter = unpaid LAWMA invoice on its due date. The 1st: list to the Estate Manager(s) only;
days 1 to 7: a reminder a day to each defaulter; days 2 to 7: "paid since" emails; the 8th:
final list. Never contacts LAWMA. Report: **LAWMA Defaulters** (Estate Manager only).

## Levy Run
Desk → Levy Run → *Run levy*: one invoice per matching unit (all / block / unit type), billed to
the Unit's owner by default; an owner of three units is billed three times.

Escalation to the landlord goes to the **Unit's** owner contact. Unit addresses read "House 5",
"House 17, Unit 2", "House 18, Flat 2" (`utils/address.py`).
