# ESTAVO acceptance checklist (demo-estate, about two hours)

An end-to-end walk through the platform for Gabriel to tick through. Each step says what to do and what you should see. Run it on **demo-estate** (staging, test mode): nothing here touches a real client, a real card or a real resident. Sign in as the people named in each step; the demo estate's residents are made up and are never messaged.

**Tags.** *(now)* can be done today. *(WhatsApp)* needs the Meta app secret and the approved template set (Q12), so it **cannot run yet**. *(live Paystack)* needs Paystack KYC to clear (subaccounts) or a real card, so it **cannot run yet**; the test-mode version is given where there is one. *(not built)* the feature is not in the platform yet. Write what you saw next to any step that does not match, with the time.

**Before you start (5 min).** `ops/check_stack.sh` ends `ALL CHECKS PASSED`. Have an authenticator app on your phone. Open the site as the demo estate's own staff, not as the Master, for steps 2 to 9. Keep the audit trail open: Console > Actions log.

| Time | Part |
|---|---|
| 0:00 | 1. Onboarding |
| 0:20 | 2. Staff sign-in with 2FA |
| 0:30 | 3. Units, residents, move-in |
| 0:45 | 4. Charge schedule change, with President approval |
| 0:55 | 5. Invoice run |
| 1:05 | 6. Card payment and Pay with Transfer, with receipts |
| 1:20 | 7. Visitor code, checked in at the gate |
| 1:30 | 8. Announcement with acknowledgement |
| 1:40 | 9. /subscription-credit |
| 1:50 | 10. The pause |
| 2:00 | 11. Scratch restore |

---

## 1. Onboard a test estate (about 20 min)

The console cannot onboard a client yet (*not built*: A2 says "Coming"). Until it can, do it the long way with a throwaway tenant, following `docs/onboarding-new-client.md`, which you can stop reading after the registry and provisioning steps.

- [ ] **1.1** *(now)* Add a throwaway tenant (for example `acc-test`, type `estate`, `status: active`, staging) to the registry as the document describes. `python3 ops/registry.py validate` prints OK. **Expect:** no duplicate-code or domain complaint.
- [ ] **1.2** *(now)* `ops/provision_tenant.sh acc-test --migrate`. **Expect:** about 25 minutes; it ends with the site's smoke check passing, and the tenant is **licensed as staging**.
- [ ] **1.3** *(now)* Console > Tenants. **Expect:** `acc-test` is listed with its plan and status. **Open** into it: you land in its desk after the admin sign-in; the console never shows a password or a link.
- [ ] **1.4** *(now)* `ops/tenant.py create-estate-president acc-test --email <your test address> --name "Test President"`. **Expect:** the test address gets a "set your password" e-mail from "<Estate> via ESTAVO". (Do not paste the link anywhere.)
- [ ] **1.5** *(live Paystack)* Create the tenant's Paystack subaccount (`ops/tenant.py paystack-subaccount`). **Cannot run yet:** Paystack answers 403 until KYC clears. Staging tenants use the test subaccount you made (Q54).
- [ ] **1.6** *(now)* `ops/check_stack.sh` again. **Expect:** ALL CHECKS PASSED with the new tenant counted.

**Clean-up at the end (ask me first):** a throwaway tenant is deprovisioned only on your word, because it deletes data.

## 2. Staff two-factor sign-in (10 min)

- [ ] **2.1** *(now)* Open the test President's e-mail, set a password, sign in on the estate's own site. **Expect:** a QR code is shown (first sign-in for a President, Administrator or Finance Office).
- [ ] **2.2** *(now)* Scan it in your authenticator app, type the 6-digit code. **Expect:** you are in; the next sign-in asks for a code straight away.
- [ ] **2.3** *(now)* Sign out, sign in with a **wrong** code. **Expect:** refused with a plain message, and you are not signed in; Frappe's own limit on repeated wrong tries applies after several.
- [ ] **2.4** *(now)* Sign in with the right code. **Expect:** it works.
- [ ] **2.5** *(now)* Console > Actions > staff 2FA reset for this user. **Expect:** it asks for **your own** current console code; with it, the user's next sign-in shows a new QR code.

## 3. Units, residents and move-in (15 min)

On demo-estate as the Estate Administrator.

- [ ] **3.1** *(now)* Unit list. **Expect:** the 20 demo units; open one: a Primary Resident is on it.
- [ ] **3.2** *(now)* Create a Unit (new Flat in a demo building). **Expect:** it saves; its charge settings default from the schedule.
- [ ] **3.3** *(now)* Add a made-up resident (a Contact with an e-mail at `@demo.estavo.invalid`, **no phone**) as Primary Resident with today as "active from". **Expect:** the unit shows them as occupant. Nothing is sent.
- [ ] **3.4** *(now)* Move-out request on another unit (Move Out Request > new). **Expect:** it starts at "Awaiting landlord clearance"; the exit form and the final balance line appear as the manual (B3) describes.
- [ ] **3.5** *(WhatsApp)* The resident opts in to WhatsApp and is told by message. **Cannot run yet.**

## 4. A charge schedule change needs the President (10 min)

- [ ] **4.1** *(now)* As the **Administrator**: Estate Settings > Default monthly charges: change one amount (for example Monthly estate dues from 10,000 to 12,000) and save. **Expect:** it does **not** take effect; an Approval Request of kind "Charge change" is created for the President, and the old amount still shows.
- [ ] **4.2** *(now)* As the **President**: Approvals. **Expect:** the request shows what changes and who asked. Whoever asked cannot approve it ("Nobody approves their own request"); the President decides an Administrator's request.
- [ ] **4.3** *(now)* Approve it. **Expect:** the schedule now shows 12,000; the log shows who asked and who approved.
- [ ] **4.4** *(now)* Reject a second change with a reason. **Expect:** nothing changes; the reason is recorded.

## 5. Invoice run (10 min)

- [ ] **5.1** *(now)* There is no button: the job runs itself on the 1st. Run it now for this month with `ops/stack.sh exec -T backend bench --site demo-estate.flexsourceltd.com execute estate_ops.billing.monthly.generate_monthly_invoices --kwargs "{'company': '<the demo estate's Company name, as in Estate Settings>'}"`. **Expect:** it prints how many invoices it created, and there is one Sales Invoice per unit with a payer, the amount from the schedule, due on the 1st of next month, never pro-rated.
- [ ] **5.2** *(now)* Open the exceptions list. **Expect:** units with no payer on record are listed there, not billed.
- [ ] **5.3** *(now)* Run it again. **Expect:** no duplicates (it says so).
- [ ] **5.4** *(now)* Print one invoice. **Expect:** the estate's name and number; **no** ESTAVO licence share anywhere.

## 6. A test card payment and a Pay with Transfer session (15 min)

Test mode only. **A real card, or a transfer that settles to a real account, cannot be used yet** *(live Paystack)*.

- [ ] **6.1** *(now)* Sign in to the resident portal as a demo resident that has an invoice. Choose **Pay** for the month. **Expect:** the amount, the processing fee **with its VAT** and the total are shown **before** you pay; ESTAVO's licence share never appears.
- [ ] **6.2** *(now)* Pay by card with Paystack's published test card (`4084 0840 8408 4081`, any future expiry, CVV `408`, PIN `0000`, OTP `123456`). **Expect:** you return to the portal with "payment received"; the invoice is paid.
- [ ] **6.3** *(now)* Staff: Gateway Transactions. **Expect:** the attempt is there with a status of success and both references; Collections and Fees shows it with the fee.
- [ ] **6.4** *(now)* Open the receipt. **Expect:** amount paid, processing fee and VAT on it; no licence share.
- [ ] **6.5** *(now)* Choose **Pay with Transfer** for another invoice. **Expect:** a one-time account number with the amount and a countdown; the session is listed as open in Gateway Transactions.
- [ ] **6.6** *(live Paystack)* Complete the transfer and see the receipt. **Cannot run yet:** a test-mode transfer settles only through Paystack's dashboard simulation. If you can simulate it there, **expect** the invoice to turn paid and a receipt to appear within a minute; if you do not, let the session expire and **expect** it to be marked expired, and the daily Finance e-mail to list it.
- [ ] **6.7** *(now)* Try to pay an amount below the minimum. **Expect:** it is refused with the minimum shown.

## 7. A visitor code, checked in at the gate (10 min)

- [ ] **7.1** *(now)* As a demo resident: Access Codes > new (Standard, visitor name). **Expect:** a 6-digit code valid for the default period (one use).
- [ ] **7.2** *(now)* Open the gate page `/gate` as a guard (a Gate Guard record with a session). Enter the code. **Expect:** it is accepted for that unit and visitor, and the use is logged.
- [ ] **7.3** *(now)* Enter the same code again. **Expect:** refused: a Standard code allows one use.
- [ ] **7.4** *(WhatsApp)* The resident is told when the visitor arrives (check-in notice). **Cannot run yet** by WhatsApp; the e-mail notice, if switched on, works.
- [ ] **7.5** *(now)* A code for a unit on an **access hold** (Access Hold > new on a unit, then try a new code). **Expect:** the hold is shown; codes already issued still work at the gate.

## 8. An announcement with acknowledgement (10 min)

- [ ] **8.1** *(now)* Estate Notice > new, type Announcement, audience all units, **Ask for acknowledgement** on, a subject and text. Save as draft. **Expect:** a draft; nothing is sent.
- [ ] **8.2** *(now)* Publish it (an Administrator's announcement may need the President's approval, depending on the estate's setting). **Expect:** it appears on the message board of the portal for residents.
- [ ] **8.3** *(now)* As a demo resident, open it and press **Acknowledge**. **Expect:** the notice shows opened and acknowledged for that household, with the time.
- [ ] **8.4** *(now)* Staff view of the notice. **Expect:** counts of opened and acknowledged, and who has not.
- [ ] **8.5** *(WhatsApp)* "Also send by WhatsApp". **Cannot run yet.**

## 9. /subscription-credit (15 min)

As the Finance Office or President of demo-estate.

- [ ] **9.1** *(now)* Open `/subscription-credit`. **Expect:** the balance, next month's charge, recent entries; a resident or an Administrator is **refused** the page.
- [ ] **9.2** *(now)* Top up by card: enter 5,000, **Show the total**. **Expect:** the card fee, with VAT, is added and shown before you pay; pay with the test card. **Expect:** the balance rises by the full 5,000 and a receipt `RCT-<year>-<number>` appears straight away.
- [ ] **9.3** *(now)* The receipt. **Expect:** it says "prepaid subscription credit" or "licence credit", never "wallet", and is not a tax invoice.
- [ ] **9.4** *(now)* Statements. **Expect:** one line per month with a PDF statement and, if the month had charges, a Tax Invoice `FLX-<year>-<number>`. If none exists yet (the first arrives on the 1st after the first month), say so here.
- [ ] **9.5** *(now)* The **Bank transfer** box. **Expect:** the bank name, account name and account number you entered, and the reference `DEM-LIC` as the narration.
- [ ] **9.6** *(now)* Make a top-up by bank transfer on the books: `ops/tenant.py wallet-credit demo-estate --category topup --amount 5000 --reason "acceptance step 9.6" --reference ACC-96`. **Expect:** a new "top-up" entry with that reference, and the balance up by 5,000.

## 10. The pause (10 min, partly)

One rule: **a lapsed licence and an empty credit are the same pause. Only staff tools stop; residents, new visitor codes, the gate, notices and payments carry on.**

- [ ] **10.1** *(now)* Look at the balance (`ops/tenant.py wallet demo-estate`). Note it.
- [ ] **10.2** *(now)* Push the credit below zero with `ops/tenant.py wallet-debit demo-estate --category adjustment --amount <more than the balance> --reason "acceptance step 10.2"`. **Expect:** the balance goes negative; `negative_since` is today; `/subscription-credit` shows the warning; **everything still works** during the 7 days of grace.
- [ ] **10.3** *(not built as a quick test)* The staff pause itself starts only when the grace days have passed, so it cannot be reached in a two-hour session. It is proved by automated tests (the services and licensing tests in CI); to see it live, ask me for a demo-only date shift on a scratch copy.
- [ ] **10.4** *(now, after the pause)* When it is paused, **expect:** staff pages say the staff tools are paused and why; a resident can still sign in, pay and get a receipt; a visitor code already issued is accepted at the gate and a **new** code can still be issued.
- [ ] **10.5** *(now)* Lift it: `ops/tenant.py wallet-credit demo-estate --category adjustment --amount <the same> --reason "acceptance, undoing 10.2"`. **Expect:** balance back above zero and the pause lifts at once, by itself.

## 11. A scratch restore (15 min)

This **never touches the live site**: the restore goes to a scratch site with its own name.

- [ ] **11.1** *(now)* `ops/backup.py run demo-estate`. **Expect:** it backs up the site (encrypted) and says where it went.
- [ ] **11.2** *(now)* Take a decrypted copy where `docs/runbook-data-recovery.md` says, then `ops/backup.py restore-scratch demo-estate <that tar>`. **Expect:** a scratch site `demo-estate-scratch.estavo.invalid` exists, and the output says the live site was not touched. (The age key is not on this host: the decrypting step is yours, as in the drill.)
- [ ] **11.3** *(now)* `ops/backup.py scratch-get demo-estate "Sales Invoice" --limit 5`. **Expect:** the five newest invoices, including the ones from step 5.
- [ ] **11.4** *(now)* `ops/backup.py drop-scratch demo-estate`. **Expect:** it removes only the scratch site, and refuses any other name.
- [ ] **11.5** *(now)* `ops/check_stack.sh`. **Expect:** ALL CHECKS PASSED; the live site was never in maintenance.

## 12. Renting a unit, from registration to rent paid (about 40 min, on rent-portal; after the R3 release is deployed)

Use **rent-portal**, the rental staging site, signed in as a staff member who holds the Estate President role (so you can approve a payee). Use an e-mail address of yours for the renter. Do not use real bank details: in test mode Paystack accepts its own test accounts.

- [ ] **12.1** *(now)* **Payee.** On a building, set the payee (the *Payee* box), choose a test bank account, and confirm the name the bank shows. **Expect:** a request for the President; after you approve it the building shows the payee's name and the last four digits only.
- [ ] **12.2** *(now)* **Invite.** Mark a unit as lettable. Open the *Renter Application* list and press *Invite a renter* (unit, a name, your e-mail). **Expect:** an application in *Invited*, and an e-mail to you with a link that works for 7 days.
- [ ] **12.3** *(now)* **Register.** Open the link in a private window. Ask for the code; it arrives by e-mail for now. Enter it, fill in the details, upload an ID photo, give the consents and submit. **Expect:** a reference on screen; the application is *Submitted*, the NIN check shows a result (the test provider: a first digit of 1 matches, 2 is a partial match, 3 no match), and the NIN itself is not shown anywhere.
- [ ] **12.4** *(now)* **Review.** As staff open the application, press *Take for review*, then *Decision, Approve*. **Expect:** with the owner's agreement switched on, it waits for the primary owner (*My estate, applications*); once they approve it, the renter exists as a Customer.
- [ ] **12.5** *(now)* **ID images.** As the President press *View ID (recorded)* on an application. **Expect:** the image opens and a *Renter ID View* record is made. As an Estate Office user the buttons refuse.
- [ ] **12.6** *(now)* **Lease.** Create a lease for the unit: a **yearly** term from the first of a month to the day before the same date next year (a term that is not whole years is refused with the end dates that fit), rent, grace days 3. Upload the signed agreement and press *Activate*. **Expect:** the lease is *Active* and the *Rent schedule* button lists one row for each period, due on its first day.
- [ ] **12.7** *(now)* **Invoice.** The daily job raises a period's invoice a few days before it is due (30 days for yearly). To see it today, give the lease a start date within that window, or ask me to run the job. **Expect:** one invoice of the rent only, no fee line, charge kind Rent, the period shows *Invoiced*, and the renter gets a plain e-mail.
- [ ] **12.8** *(now, test mode)* **Pay rent online.** Sign in as the renter and open *Pay*. **Expect:** *Pay the rent owed* and *Pay part of the rent*, with **no processing fee** on the breakdown. Pay part with a Paystack test card. **Expect:** the invoice is part paid, the period shows *Part paid*, and the estate's own *Pay everything* amount never included the rent.
- [ ] **12.9** *(now)* **Books.** In the estate's accounts open the journal entry for that payment. **Expect:** *Rent Payable to Owners* debited and the Paystack clearing account credited by the same amount (Q66: tell me if your accountant wants it booked differently).
- [ ] **12.10** *(after the next deploy)* On an active monthly lease choose Actions > Propose a rent change (10%, any reason), then Serve the notice. **Expect:** a first date that is the first day of a rent period at least one month away; a PDF attached; an e-mail with a link. Open the link in a private window. **Expect:** only "A notice about <unit>" and a **View my notice** button, no rent figures, and the review still shows no "First opened". Choose View my notice. **Expect:** a code arrives at the renter's e-mail; a wrong code is refused; the right one shows the old and new rent and the two buttons, and now the review shows when it was first opened and "Code by e-mail". Accept: **Expect:** the Rent schedule shows the new rent from that date on, invoiced rows unchanged. On a second review use Object: **Expect:** the rent stays, staff are e-mailed, Confirm or Withdraw is offered.
- [ ] **12.11** *(after the next deploy)* Serve a review and only open the link (do not press the button), several times. **Expect:** it is still not opened; after the unopened alert days (set it to 0 in Estate Settings > Rent reviews, then wait for the next daily run or ask me to run it) you are e-mailed that it was not opened and the renter gets a fresh link, and the old link shows "This link is not valid". On the review choose **Record service by hand or post** (a date and a scan): **Expect:** the service is shown on the review, and with *Silence after a delivered notice counts as acceptance* on it becomes accepted on the day before the first affected rent is invoiced. Switch that setting off on a third review: **Expect:** silence never accepts; **Record the renter's written acceptance** does. If you are signed in to the portal as the renter, View my notice needs no code.
- [ ] **12.12** *(after the next deploy)* On an active lease choose Actions > Offer a renewal (a whole number of rent periods), then Send the offer. Open the link in a private window. **Expect:** only "An offer about <unit>" and View my notice, no terms. Confirm with the e-mailed code: **Expect:** the terms and I accept / I decline. Accept: **Expect:** the offer shows Accepted and a Draft renewal lease exists for you to activate; the old lease is still Active. On a second lease Decline: **Expect:** you are e-mailed, no lease is made.
- [ ] **12.13** *(after the next deploy)* On an active monthly lease choose Actions > Give notice to quit, with a reason and a date only a few days away. **Expect:** a warning that it is shorter than the notice period; it can still be saved, marked short. Change to no date: **Expect:** the earliest date is one month away. Serve it. **Expect:** the lease shows Notice served, the Rent schedule has no period after the quit date, and the renter's e-mail has the PDF. Open the link in a private window: **Expect:** only View my notice; with the code you see the notice and I have received this notice. Withdraw it: **Expect:** the lease is Active again and the later rent periods are back. In Estate Settings > Quit notices check the Lagos wording. On a notice whose quit date has passed (status Holding over) choose Charge use and occupation: **Expect:** the amount offered is the last rent, another amount asks for a reason; the next daily run raises one invoice per rent period after the quit date, labelled use and occupation (not rent), and the move-out statement lists it on its own line. Recording the move-out stops it.
- [ ] **12.14** *(after the next deploy)* On a lease with an unpaid rent invoice and a recorded deposit choose Actions > Record the move-out (today). **Expect:** the lease is Ended, the unit vacant, a Lease Move Out with the rent owed and the deposit shown, and the net owed. Agree a deduction and open the Statement (PDF). Choose Mark as settled and issue the certificate without ticking that the balance is paid: **Expect:** a message that the certificate is held back. Choose Mark as settled again on a second move-out, this time ticking "ask for approval to issue it with the balance" and giving a reason: **Expect:** no certificate yet, an approval request for the Estate President (for a rental business, a card on the owner's portal page) showing the reason; approving it issues the certificate marked with the balance and e-mails the owner; rejecting it leaves it held back. On the first move-out choose Issue the certificate and tick that the balance is now paid: **Expect:** a Certificate of Exit with a number and a PDF with a QR. Scan or open its link while signed out: **Expect:** "This certificate is genuine" with the number, name, unit and dates and no amounts. Withdraw it: **Expect:** the link now says it can no longer be confirmed. On a second move-out with nothing owed: **Expect:** the certificate is issued at once.
- [ ] **12.15** *(after the next deploy)* Open each of the six rental reports (Occupancy board, Vacancy report, Rent roll, Rent arrears, Lease calendar, Occupancy rate) as an Estate Office user, then as the Auditor. **Expect:** all open for both; a resident cannot open them. Check against what you know: the board shows each rentable unit with its renter and rent; vacancy lists the vacant ones with an estimate of the rent lost; the rent roll shows the rent now (after any rent change) and the next due date; arrears are in age bands; the calendar lists the next 120 days; the occupancy rate shows today and, after a month end, that month.
- [ ] **12.16** *(after the next deploy)* On rent-portal, give a renter and the building's primary owner e-mail addresses you can read. On a lease with an unpaid invoice due in three days (or change the due date) wait for the next daily run, or ask me to run it. **Expect:** the renter gets "Rent for <unit> is due in 3 day(s)" and the owner a copy worded for them; the same reminder is not repeated the same day. With the due date more than a week in the past: **Expect:** an overdue reminder, then another a week later, at most four. For a lease ending within 14 days (monthly): **Expect:** the renter and the owner are told and each Estate Administrator has a task. In Estate Settings > Rent and lease reminders switch reminders off: **Expect:** none of these go.
- [ ] **12.17** *(after the next deploy)* Open Reports > Owner statement for an owner of a rented building (last month). **Expect:** their share of rent invoiced, paid online, collected by the estate, handed over, still held, and the deposits; the note that the ESTAVO fee is not deducted. Sign in to the portal as that owner: **Expect:** an *Owner statement* link on the home page showing the same figures, with a PDF. Sign in as a renter: **Expect:** *My tenancy* with the rent, the next due date and the periods; the renter cannot open the owner's statement.
- [ ] **12.18** *(only when NETAVO's sandbox exists; today it is mock-tested only)* Grant `isp_netavo` to a staging client in the console, connect it with `netavo-connect` (sandbox), switch on *ISP integration (NETAVO)* in its settings. On a unit: *Link to an internet service* (username), confirm what NETAVO found; *Internet status*; *Place a hold* with a reason: **Expect** a preview, then the hold, and the status shows it as a reason; *Release ESTAVO's hold*. Switch `netavo-pause on`: **Expect** no new hold, a release still works.
- [ ] **12.19** *(release 1b; needs NETAVO's sandbox and a webhook subscription; `isp_netavo` cannot be granted before 1b is merged)* With the staging client connected: `ops/tenant.py netavo-webhook <tenant> --connection-id <id> --secret-file <file>`, commit the registry file. Place a hold: **Expect** the status panel says pending and the resident's home page shows nothing until NETAVO sends `hold.applied`, then "Your internet service has been paused by the Estate Office because of ..." (and, for unpaid dues, the amount and a Pay link) and one e-mail. Release it: **Expect** the home page says the internet will be restored shortly, and "back" only after `service.restored`. While the provider's own bill is unpaid: **Expect** "Your internet provider also needs payment." and no account numbers. As the President, *Terminate* with an attachment: **Expect** an Approval Request, nothing sent; another President (or an Administrator with a reason, if you are the only one) approves, then it is sent. Switch an estate's notifications on for the first time: **Expect** one "your current balance" e-mail per household.
- [ ] **12.20** *(training material, 1 Jan)* Open `~/estavo-stack/manual/ESTAVO-Quick-Start-Cards.pdf` after the next PDF build. **Expect:** seven pages, one card per role (Estate Administrator, Estate Office, Finance Office, Estate President, Security Gate, Landlord, Renter), each a "your daily tasks, step by step" with the menu path. **Walk each card as that role on demo-estate** (or rent-portal for the Renter) and tell me every path or step that does not match the screen: the paths come from the manual, not from clicking through.
- [ ] **12.21** *(practice site; slow, about half an hour)* `ops/tenant.py training-site demo-estate`. **Expect:** `demo-estate-training` is made with `ok: true`. Sign in on it, make a mess (add a charge, pay something), then `ops/tenant.py training-reset demo-estate-training`. **Expect:** the mess is gone, the units and people are back, and a message to a made-up resident reaches nobody. Then `ops/tenant.py training-remove demo-estate-training --confirm <its site name>` and commit the removal.
