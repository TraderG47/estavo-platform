# B8 · Rentals

Applies to: main @ fb6ad5c, 26 Dec 2026  ·  Status: DRAFT for review (batch 3)

## What is available now
_Status: **Partly live**: switched on for estates and rental businesses that let units. Rent invoices, receipts, reviews, quit notices and the exit certificate are still to come, and this page does not describe them._

### Properties, owners and who rent is paid to
- A **Building** can have several **owners**, each with a share and dates; exactly one is the **primary owner**. A unit can be marked **lettable**, and its occupancy shows *Occupied*, *Reserved*, *Notice served*, *Holding over* or *Vacant* from its leases.
- **Who rent is paid to** (the building's payee) is set in the building's own box: choose the bank, enter the account number, and the account name is looked up and shown for you to confirm. **Setting or changing it always waits for the Estate President's approval**, and nobody approves their own request. If the bank's account name matches none of the building's owners, you must give a reason and the President sees a warning. When it is approved the primary owner is told by e-mail.

### Rent agreements (leases)
- A **Lease** belongs to one lettable unit, with its renters (the first is the lead and is billed), start and end dates, the rent frequency (monthly, quarterly, half-yearly or yearly, as your estate offers them in *Rent agreements* in B2), the rent per period, and the deposit and fees, which are recorded and never billed here.
- **One live lease per unit on any date.** A draft may overlap another; it is checked when you activate it.
- **To activate a lease you upload the signed agreement** (unless your estate has switched that rule off) and press *Activate*. The President, Administrator and Estate Office can do this. After activation the unit, dates and rent are not edited on the form: dates and frequency change through *Change terms*, with a reason that is logged. A **renewal** is a new linked draft; the old lease is marked *Renewed* when the new one starts.
- Each night a lease inside its final window shows as *Expiring*, and the day after it ends it shows as *Expired* unless it has been renewed.
- **Documents** are private and versioned: uploading the same type again replaces the earlier one without deleting it. A renter's ID document is visible only to the Estate President and the Administrator.

**The rent schedule.** When a lease is activated ESTAVO lists every rent period of its term (the *Rent schedule* button on the lease). Periods count from the lease start date, so a lease that starts on the 31st has periods on the 28th, 30th or 31st as the month allows. Rent is due on the first day of each period. **Nothing is prorated, so a term must be a whole number of periods** (a yearly lease from 1 March runs to 28 February): activation is refused otherwise, and the message names the end dates that fit. If a lease ends early the period the renter is already in stays (it was billed in advance) and the later periods are marked *Stopped*. Once rent has been invoiced the start date and frequency can no longer change. **Rent invoices.** Each day ESTAVO raises one invoice for every rent period whose invoice date has come (the due date less the lease's lead days: 7 days for monthly rent, 14 for quarterly, 21 for half-yearly, 30 for yearly). The invoice is to the lead renter, for the rent only: **no ESTAVO fee or VAT ever appears on a renter's invoice**. It is never raised twice, and never a year ahead. The renter gets a plain e-mail that it is ready. The period then follows its invoice: *Invoiced*, *Part paid*, *Paid*, or *Overdue* once the due date plus the lease's grace days has passed. Rent is booked to a liability account, *Rent Payable to Owners*, because it is the owners' money, not the estate's income. **Rent is paid separately from estate charges.** It is never part of the estate's own *Pay everything* amount, because rent goes straight to the building's payee, not to the estate. Where the building has an active payee (the payee box above), the renter sees *Pay the rent owed* and *Pay part of the rent* on their pay page, by card or one-time transfer; they pay exactly the rent, with **no processing fee added**, and the oldest period is settled first. Until a building has an active payee there is no online rent payment for it. Record a rent received in cash or by transfer as a payment against the invoice, as for any other invoice. **Late fees** are off by default (*Rent late fees* in the estate settings). When on, rent still unpaid after its due date plus the lease's grace days gets a late fee: a fixed amount or a percentage of the rent still owing, once, or again each month up to a limit you set. **A late fee is always a separate invoice to the renter**, never added to the rent, and there is never a fee on a fee. It is paid to the building's payee with the rent, and the rent settles before its fee. To waive an unpaid late fee (President, Administrator or Finance Office, with a reason) open the fee invoice and press *Waive this late fee*; the invoice is cancelled; above your waiver approval limit the request waits for the Estate President. A waived fee still counts toward the limit, so it is not raised again. A fee that has been part-paid cannot be waived.

**Where the buttons are.** On a **lease** form: *Activate* (a draft), then under *Actions*: *Change terms*, *Renew* and *Mark as in dispute*. On the **Renter Application** list: *Invite a renter*. On an application form: *Take for review*, then *Decision* (*Approve* or *Reject*), and *View ID (recorded)* for the President and Administrator.

### Registering a renter
Nobody can sign up by themselves. The office invites a person for a particular unit:
1. **Invite** from the unit: enter the person's name and e-mail address. They get a personal link that works for **7 days** and only until they submit.
2. The person asks for a **code** on that page, which is sent to them, and types it in. Nothing is saved before this.
3. They fill in their details (name as on the ID, date of birth, phone, NIN, address history, work, next of kin, how many will live in the unit, and a guarantor where your estate requires one), upload the **front of an ID** (a driver's licence, international passport, voter's card or NIN slip; back and a selfie are optional) and tick **three separate agreements**: use of their information for the tenancy, the NIN check, and contacting their previous landlord and guarantor. The page shows your privacy notice; each agreement is recorded with its time and the notice version.
4. The **NIN is checked** with an identity checking service. The result shows as *Match*, *Partial match* or *No match*. The NIN itself is not kept after the check, only its last four digits. If the service is down the check shows *Pending* and is tried again each day; **an application is never approved while the check is pending.**
5. The office takes the application **for review**, then approves or rejects it. A *No match* can be approved only with a reason. Rejecting needs a reason.
6. If your estate requires it (on by default), the **primary owner must agree** before the approval is final. They are e-mailed and decide in **My estate > Applicants waiting for you**. They see the applicant's work, household and check result, not their ID or contact details.
7. Approval creates the renter, ready to be put on a lease.

**Privacy.** ID images cannot be opened from the application; only the Estate President and Administrator can view them, through one button, and **every view is recorded**. Nothing is sent by WhatsApp. A **rejected application is deleted with its images 90 days after the decision**. An **approved renter's ID images are deleted 12 months after their last lease ends** (or 12 months after approval if no lease was ever made); the NIN result and the application stay. **A lease in dispute keeps the images:** on the lease, *Actions, Mark as in dispute* (with a note; *Close the dispute* when it is settled). Both are logged. Your lawyer should approve the privacy notice and the agreement texts; ESTAVO supplies a plain default and does not review legal wording.

### Settings for rentals (B2)
*Rent agreements* (which frequencies you offer, whether a signed agreement is required) and *Renter registration* (guarantor required, owner must agree, privacy notice version).

### Rent held for owners

Rent that renters pay online goes straight to the building's payee. Rent paid in cash or by deposit is recorded as a normal payment and stays with the estate until the Finance Office pays it to the owner. **Rent held for owners** (Reports) lists, for each owner and building, what was collected this way, what has been handed over and what is still held. A co-owned building's rent is split by the owners' shares on the day it was paid.

To record a payment to an owner, open the report and choose **Record a handover**: pick the building, the owner, the amount and the cash or bank account it was paid from. The estate cannot hand over more than it holds. A handover is never edited or deleted; if it was a mistake, open it and choose **Reverse this handover**.

### Changing the rent (rent reviews)

The rent on a lease never changes by editing it. On the lease choose **Actions > Propose a rent change**, give the new rent or a percentage, the reason, and (if you wish) the date. A date you leave out is the first one that fits: the first day of a rent period that is not yet invoiced and is at least the notice period away (settings: *Rent reviews*, 1 month for monthly rent and 3 months otherwise). The review starts as a **Draft**; nothing has been sent.

**Serve the notice** on the review form: the renter gets the notice as a PDF and an e-mail with a personal link (`/rent-review/...`), where they choose **I accept** or **I object** (an objection needs a reason). The notice period counts from the day you serve it, so serve it on the day you mean it.

- **Accepted** (the renter accepted, or you confirmed an objection after talking to them): the rows of the rent schedule from the new date follow the new rent. A row that is already invoiced never changes.
- **Objected**: the rent stays as it is and the estate office, the staff roles and the building's owner are e-mailed. Open the review and **Confirm the new rent** (say what was agreed) or **Withdraw** it. A revised proposal is a new review.
- **No answer**: the notice takes effect anyway. The day before the first affected rent would be invoiced, an unanswered notice becomes accepted on its own.
- On its date the review becomes **Effective** and is written to the lease's change log. **Withdraw** works at any point before that and puts the rows back.

Only one review is open on a lease at a time. **Rent history** on the lease lists the rent it began with and each review with its date. A renewal continues at the rent in force unless you give a different rent. The words of the notice are in the settings and should be reviewed by a lawyer. WhatsApp replies (ACCEPT or OBJECT) wait for the approved templates.

