# B8 · Rentals

Applies to: main, 31 Dec 2026  ·  Status: DRAFT for review (batch 4)

## What is available now
_Status: **Live on the staging rental business (rent-portal); not yet used by a real client**. Everything on this page is built and tested: properties and owners, leases, registering a renter, the rent schedule, invoices, online rent, late fees, rent held for owners, rent reviews, renewal offers, quit notices, move-out and the exit certificate, reminders, reports and owner statements. What waits is listed at the end (WhatsApp, the ESTAVO fee on offline rent, live card payments)._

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
In the estate settings: *Rent agreements* (which frequencies you offer, whether a signed agreement is required), *Renter registration* (guarantor required, owner must agree, privacy notice version), *Rent late fees*, *Rent reviews* (notice periods, the wording of the notice, whether silence after a delivered notice counts as acceptance, the unopened-notice alert), *Quit notices* (the periods and the wording) and *Rent and lease reminders* (the days and the repeat). Chapter B2 lists every one with its default.

### Rent held for owners

Rent that renters pay online goes straight to the building's payee. Rent paid in cash or by deposit is recorded as a normal payment and stays with the estate until the Finance Office pays it to the owner. **Rent held for owners** (Reports) lists, for each owner and building, what was collected this way, what has been handed over and what is still held. A co-owned building's rent is split by the owners' shares on the day it was paid.

To record a payment to an owner, open the report and choose **Record a handover**: pick the building, the owner, the amount and the cash or bank account it was paid from. The estate cannot hand over more than it holds. A handover is never edited or deleted; if it was a mistake, open it and choose **Reverse this handover**.

### Changing the rent (rent reviews)

The rent on a lease never changes by editing it. On the lease choose **Actions > Propose a rent change**, give the new rent or a percentage, the reason, and (if you wish) the date. A date you leave out is the first one that fits: the first day of a rent period that is not yet invoiced and is at least the notice period away (settings: *Rent reviews*, 1 month for monthly rent and 3 months otherwise). The review starts as a **Draft**; nothing has been sent.

**Serve the notice** on the review form: the renter gets the notice as a PDF and an e-mail with a personal link (`/rent-review/...`). The page first shows only that a notice is waiting and a **View my notice** button, so that a mail filter or link scanner that follows the link never counts as delivery. The renter signs in to their portal, or enters the 6-digit code we e-mail to the address we hold; only then do they see the rent and choose **I accept** or **I object** (an objection needs a reason). The review records when it was first opened and how it was confirmed. The notice period counts from the day you serve it, so serve it on the day you mean it.

- **Accepted** (the renter accepted, or you confirmed an objection after talking to them): the rows of the rent schedule from the new date follow the new rent. A row that is already invoiced never changes.
- **Objected**: the rent stays as it is and the estate office, the staff roles and the building's owner are e-mailed. Open the review and **Confirm the new rent** (say what was agreed) or **Withdraw** it. A revised proposal is a new review.
- **No answer** depends on whether the notice is known to have reached the renter. *Delivery is shown* when the renter opened the notice (pressed View my notice and confirmed the code or signed in; a bare visit to the link does not count), or when you recorded that you served it by hand or by post (**Record service by hand or post** on the review, with the date and a scan of the served copy). A delivered notice with no answer becomes accepted on its own the day before the first affected rent would be invoiced, unless you switched off *Silence after a delivered notice counts as acceptance* in the settings (then it needs the renter's own Accept, or **Record the renter's written acceptance**).
- **Not opened and not served by hand or post**: the first affected rent is invoiced at the old figure, and you and the building's owner are e-mailed to serve it by hand. Once delivery is shown the new rent starts at the first rent period after that day and at least the notice period away; the review shows the new date and why it moved.
- **Unopened after a few days** (3 by default, a setting): you and the owner are e-mailed once and the renter is sent a fresh link; the old link stops working.
- On its date the review becomes **Effective** and is written to the lease's change log. **Withdraw** works at any point before that and puts the rows back.

Only one review is open on a lease at a time. **Rent history** on the lease lists the rent it began with and each review with its date. A renewal continues at the rent in force unless you give a different rent. The words of the notice are in the settings and should be reviewed by a lawyer. WhatsApp replies (ACCEPT or OBJECT) wait for the approved templates.

### Renewal offers

When a lease is coming to its end, choose **Actions > Offer a renewal** on it: give the date the new term ends (it starts the day after the lease ends unless you say otherwise), the rent (the rent now, after any rent change, unless you give one) and a note. The new term must be a whole number of rent periods. The offer starts as a **Draft**; **Send the offer** on its form e-mails the renter a personal link, open for 14 days (never beyond the start of the new term).

The renter sees only that an offer is waiting until they sign in to their portal or confirm the code we e-mail them (the same check as for a rent notice); then they see the terms and choose **I accept** or **I decline**. There is no acceptance by silence.
- **Accepted** (by the renter, or by you recording their written acceptance): the renewal lease is made as a **Draft** for you to check and activate. The old lease becomes *Renewed* only when you activate the new one.
- **Declined**: you are e-mailed, to decide whether to start a quit notice or a move-out.
- **Not opened** after a few days: you are e-mailed once and the renter gets a fresh link. **Record service by hand or post** (with a scan) works as for rent reviews.
- **Not answered** by the date it was open until: the offer lapses and you are e-mailed once. **Withdraw** works until it is answered.

### Quit notices

**Actions > Give notice to quit** on a running lease starts a Notice to Quit from the estate; **Actions > Record the renter's notice to quit** records a renter's own notice (the renter gets an acknowledgement PDF). You give the date the renter must have left by, or leave it out for the earliest date the notice period allows.

**The notice period.** A lease can carry its own period from its agreement, and that always wins. Otherwise the estate's settings apply (*Quit notices*): monthly 1 month, quarterly 3, half-yearly 3, yearly 6. These defaults follow the Lagos Tenancy Law 2011, which doesn't apply in Apapa, Ikeja GRA, Ikoyi or Victoria Island or outside Lagos. Your lawyer confirms the periods for your properties. The period counts from the day the notice is served. If you pick an earlier date the system warns you but does not stop you, and the notice is marked short.

**Serving.** **Serve the notice** e-mails the renter the Notice to Quit as a PDF and a personal link. As with other notices the page first shows only **View my notice**: the renter signs in to their portal or confirms an e-mailed code, then sees the notice and can choose **I have received this notice** (this confirms receipt, not agreement; the notice stands either way). Served by hand or post instead? **Record service by hand or post** with a scan of the signed copy.

**While the notice runs** the lease shows *Notice served* and **no rent period is made after the quit date** (the period the date falls in is kept: rent is billed in advance, and nothing already invoiced changes). The renter and the office are reminded at 30, 7 and 1 days before the date. If the date passes with the renter still there the notice becomes *Holding over*, the unit shows it, and the office and the building's owner are e-mailed once; further legal steps are recorded as documents on the lease. **Withdraw** brings the lease back to running and puts the rent periods back.

**Use and occupation (holding over).** When a notice has reached *Holding over*, you can choose **Charge use and occupation** on it. It is off unless you switch it on. Each rent period that begins after the quit date is then invoiced (like rent, credited to Rent Payable to Owners and payable the same way) at **the last rent**, or at another amount if you give a reason. The invoice and the settlement statement call it **use and occupation, not rent**. It stops when you record the move-out; **Stop charging use and occupation** switches it off earlier, and invoices already raised stay.

**Arrears alert.** When a monthly lease is 6 months' rent in arrears, or a quarterly or half-yearly lease a year's, the office and the owner are e-mailed once: *the tenancy may have lapsed under s.13; take legal advice*. ESTAVO changes nothing on the lease by itself.

### Moving out, the settlement statement and the exit certificate

**Actions > Record the move-out** on the lease takes the day the renter left, the condition of the unit and whether the keys came back. Recording it **ends the lease**, the unit shows as vacant from the next day, no rent period is made after that day (anything already invoiced stays), and a running quit notice is marked completed. It also makes the **settlement statement**: the rent, late fees and levies still owed, **less the deposit held** (as recorded on the lease), **plus the deductions you agree** (damage, unpaid utilities, each with a note). **Net** above zero means the renter owes; below zero means it is refundable to the renter. *Refresh the figures* recalculates from the books, *Agree deductions* sets the deductions, and *Statement (PDF)* makes the document to give the renter. The deposit itself is settled offline by whoever holds it.

**Mark as settled and issue the certificate** records how it was settled and issues the **Certificate of Exit** (a PDF with a unique number, e-mailed to the renter and kept with the lease documents). Its QR code and link open a public page that confirms only that the certificate is genuine: number, name, unit and dates, never an amount.
- **Nothing owed**, or the renter has paid the balance (tick it): the certificate is issued at once.
- **Money still owed**: by default the certificate is **held back**. Come back to the move-out and choose *Issue the certificate* once the balance is paid. To issue it anyway, **marked with the balance**, you give a reason and **ask for approval**: the Estate President decides (in a rental business, the building's primary owner decides in their owner portal). The settlement stays recorded meanwhile. When it is approved the certificate is issued with the reason recorded and the building's primary owner is told; if it is rejected the certificate stays held back.
- A certificate issued by mistake is **withdrawn**: its public page then says it can no longer be confirmed.

### Reminders

A daily job sends **e-mail** reminders (WhatsApp follows when the rental templates are approved), each to the renter with a copy worded for the building's primary owner. They are switched on by default (*Rent and lease reminders* in the settings):
- **Rent due**: before the due date (monthly rent 3 and 1 days, other frequencies 14, 7 and 1 days) and on the due date, while the invoice is unpaid.
- **Overdue**: when the lease's grace days have passed, then every 7 days, at most 4 times.
- **Lease ending**: monthly leases 14 and 7 days before the end, the others 90, 60 and 30 days. The renter and the primary owner are told, and each Estate Administrator gets a task to decide on renewal.
All the day counts are settings. A reminder is sent once for each step: if the job starts late, the nearest step that applies is sent, not all of them.

### Owner statements and the portal

**Owner statement** (Reports) shows one owner's share for a period: the rent invoiced, what renters paid **online straight to the owner's account**, what the estate **collected offline**, what the office **handed over**, what the estate **still holds** for the owner, and the deposits recorded for the building. Shares apply on the date of each invoice and payment. The ESTAVO fee is not deducted from rent yet, and the statement says so.

An owner of a rented building also sees it themselves: **Owner statement** on their portal home (a month at a time, with a PDF), only for their own buildings. A **renter** sees **My tenancy**: the lease, the rent now, the next due date, every rent period with its status, and any notice to quit running. Nobody sees another person's statement or tenancy.

### How a notice is delivered, and how we know it was received
Four notices go to a renter through a personal link: a **rent review**, a **renewal offer**, a **notice to quit** and (for the owner) a **certificate approval**. The same rules apply to the renter's three:
- **A plain visit to the link proves nothing.** Mail filters, link previews and security scanners open every link in a message, so the page first shows only that a notice is waiting and a **View my notice** button. No figures, and nothing is recorded.
- **The renter confirms who they are.** They sign in to their portal as themselves, or enter a 6-digit code ESTAVO e-mails to the address it holds (10 minutes, 5 tries, used once). Only then is the **opening recorded** (first opened, and by what means), and only that browser sees the notice and its buttons. Answering without confirming is refused.
- **Hand or post is recorded with a scan.** If you serve a notice in person or by post, record it on the notice with the date and a scan of the signed copy: that counts as delivery.
- **Not opened?** After a few days (a setting) you and the owner are e-mailed once and the renter gets a fresh link; the old link stops working.
- **Silence.** A rent review binds on silence only when delivery is shown (opened, or served by hand or post with a scan), and only if your estate allows it (a setting, on by default). A renewal offer never binds on silence. A notice to quit stands whether or not the renter confirms they received it.
Estate announcements (`/n/` links) are not legal notices and keep their plain tracking: the *Announcement reach* report says its "opened" figure may include automatic scanners, and *acknowledged* is the reliable one.

### Messages are held until Flexsource switches notifications on
Every rental message a daily job sends (invoice e-mails, reminders, alerts, quit reminders) is **held while your estate's notifications are off**, like all other automatic messages, and is not marked as sent: it goes once they are switched on. A message you send yourself by pressing a button on one account (serving a notice, recording a renter's notice) is never held.

### What is not live yet
- **WhatsApp for rentals** (invitations, codes, the rent and notice templates, and the owner commands STATEMENT, UNITS and ARREARS) waits for Meta's approval of the templates; everything above is by e-mail and the portal.
- **The ESTAVO fee on rent collected offline** waits for your fee terms (the percentage and the per-unit minimum). Owners see no fee line until they are set.
- **Live card payments** wait for the Paystack KYC and for Flexsource to name your estate. Until then every payment is a test payment.
