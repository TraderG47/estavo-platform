# B1 · Roles and approvals

Applies to: main @ d1e6851, 26 Dec 2026  ·  Status: DRAFT for review (batch 2, second pass)

Every person who signs in has one or more **roles**. A role decides what the person can see and do. The estate's roles are the same for every estate.

## Every role: what it can see and do
_Status: **Live**_

| Role | What they can do | What they can never do |
|---|---|---|
| **Estate President** | Governs the estate: reads all reports, finances, documents and history; **approves or rejects** the sensitive actions below; the only role that appoints or removes an Estate Administrator; receives the estate's digests and licence notices | Day-to-day data entry |
| **Estate Administrator** | Full estate operations: units, residents, billing, settings, access codes; creates staff and gives them roles below their own; switches on the services in your plan | Appoint another Estate Administrator |
| **Estate Office** | Units, occupants, move-in and move-out, notices, issues, access-code administration. Can read buildings and units; changes to them are made by the Estate Administrator or President | Billing, estate settings, the financial ledger |
| **Finance Office** | Billing, invoices, payments, receipts, statements, finance reports. Reads the household structure. Sees the licence credit and its documents (B9) | Estate settings |
| **Auditor** | Reads the finance records and reports, and the unit reports (Vacant units, Ownership conflicts); can print and export. Does **not** open the reports that show individuals (visitors and gate movements, former residents, guards, residents' message and contact details, payers' names): B10 lists them | Create, edit, delete, submit or cancel anything |
| **Security Gate** | The gate page only: check-in and check-out, code verification, manual gate entries | Anything else; no back-office access |
| **Landlord** (portal) | Sees the units they own, their occupants and tenants, gets statements for their units, can pay on a tenant's behalf | The back office |
| **Resident** (portal) | Their own portal only: their bills, payments, access codes, the message board | The back office |

A person can hold both Landlord and Resident. **Levels:** President > Administrator > Estate Office = Finance Office > Auditor = Security Gate > Landlord = Resident. **A role can give out only roles below its own level**, so an Estate Office user can never make someone an Administrator, and an Administrator cannot make another Administrator.

**What is and is not deleted.** Staff users and financial records (invoices, payments, receipts, approvals, the subscription credit) are never deleted: a user is switched off, and a mistake is corrected by a new entry. Disabled guards, old gate records and old access codes are removed or archived on the schedule in your settings (B2, *Retention*). Personal data is deleted when your estate leaves ESTAVO, after the retention period in your agreement.

## What needs the President's approval, thresholds, how approving works
_Status: **Live**_

**Always waits for the President:**
- Changes to the estate's **charge schedule** (an amount changed, a charge added or removed).
- A new **levy** (a levy run).
- A unit's own charge amount **raised above** the schedule.

**Loosening the rules also waits.** Raising one of the limits below, or switching off the approval of announcements written by the Estate Office, is held for the Estate President (the other changes in the same save go through). Making the rules stricter (a lower limit, approval switched on) takes effect at once.

**Waits only above your estate's threshold** (Estate Settings → *Estate President approvals*; the default of 0 means *everything* of that kind waits):

| Kind | Setting | What counts |
|---|---|---|
| Waivers and discounts | *Waivers and discounts above* | A unit's charge waived or set below the schedule, a discount, a credit note |
| Write-offs | *Write-offs above* | A write-off |
| Refunds | *Refunds above* | A refund |

**Never waits:** assigning units to existing charges (adding or removing a unit's charge, who pays it, switching it on or off), the estate's first charge schedule when it is set up, a new unit's first charges, and routine changes of occupants (move-in, move-out, deputies, household).

**How it works:**
1. A staff member does the action as usual. Instead of taking effect it is **sent for approval**; the request records who asked, what, the amount and a short summary. A change is not saved until approved: the new state is held on the request.
2. The Estate President opens the request and **approves** (optionally with a note) or **rejects with a reason** (at least three characters). A rejection changes nothing.
3. On approval a held change is applied at once. For an invoice or payment that ESTAVO would not let the staff member **finalise** ("submit") until it was approved, the staff member now finalises it again and it goes through.
4. The requester is told the outcome. **Nobody approves their own request**, even if one person holds more than one role. If the President made the request, **another Estate President approves it**. If your estate has only one President, **an Estate Administrator may approve it, and must give a reason**: it is recorded as "approved for the President by the Administrator", and Flexsource is told. Every request and decision is kept for good, with who decided and when.

## Adding and removing staff
_Status: **Live**_

- **Add:** the Estate Administrator (or the President) creates the person's user (name and e-mail), chooses their role or roles, and saves. The person gets an e-mail to set their password. Only roles below your own level are offered.
- **Two-factor sign-in:** the **Estate President, the Estate Administrator and the Finance Office** must use an authenticator app. The first time such a person signs in, ESTAVO shows a QR code: they scan it with an authenticator app (Google Authenticator, Microsoft Authenticator or similar) and then type the 6-digit code from the app at every sign-in. The Estate Office is not asked for it (a person who also holds one of the three roles is), and guards use one-time keys. **A lost or new phone:** the person writes to support@flexsourceltd.com and Flexsource resets their authenticator; the next sign-in shows a new QR code.
- **Appoint an Estate Administrator:** only the Estate President does this.
- **Change a role:** edit the user and tick or untick the role. The change applies from the person's **next page load**: they do not need to sign in again (a menu they did not have before appears when the page is refreshed).
- **Remove:** untick *Enabled* on the user. They can no longer sign in, and everything they did stays on record under their name. Users are disabled, never deleted. Do this the day someone leaves.
- **Security Gate guards** can also sign in with one-time keys sent to their WhatsApp where that is switched on (B2, *Guard login with one-time keys*); a guard who does not sign in for the number of days set in B2 is disabled automatically.
