# WhatsApp message templates (submit in WhatsApp Manager)

Eighteen templates, all **Utility**, **English (`en`)**, footer **Kingsbay Estate**.
Create each in WhatsApp Manager → Message templates → Create template and copy
the fields exactly as shown; `{{1}}`, `{{2}}`… are Meta's variable syntax. Paste the
**samples** into the "Add sample" boxes (Meta requires one per variable). No header.

## Submission order

**Billing first (#3, #4, #5), then the rest.**

| Order | # | Name | Category |
|-------|---|------|----------|
| 1 | 3 | `kingsbay_invoice_issued` | Utility |
| 2 | 4 | `kingsbay_payment_receipt` | Utility |
| 3 | 5 | `kingsbay_payment_reminder` | Utility |
| 4 | 1 | `kingsbay_number_confirmation` | Utility |
| 5 | 2 | `kingsbay_household_invite` | Utility |
| 6 | 6 | `kingsbay_landlord_overdue` | Utility |
| 7 | 7 | `kingsbay_issue_update` | Utility |
| 8 | 8 | `kingsbay_monthly_statement` | Utility |
| 9 | 9 | `kingsbay_levy_notice` | Utility |

Once a template shows **Active**, paste its name into the matching field in
**Estate Settings → WhatsApp message templates** (landlord escalation: under
"Escalation to landlord").

## Submitting and tracking templates through the API

The nine templates are defined once in `estate_ops/whatsapp/template_api.py` (the
same wording as below, in submission order) and can be submitted to Meta without
WhatsApp Manager. Nothing here sends a message to a resident; the master switch is
unchanged.

**Setup (site_config.json):** `whatsapp_access_token` (the system-user token, already
there) and `whatsapp_business_account_id` (the WhatsApp Business Account ID, shown in
WhatsApp Manager / Meta Business Settings → WhatsApp accounts; a phone number ID is
*not* the same thing). The token needs `whatsapp_business_management`.

**Submit:** `bench --site <site> execute estate_ops.whatsapp.template_api.submit_all`
sends `POST /{WABA_ID}/message_templates` for each template in order (category
`UTILITY`, language `en`, body with `example.body_text`, footer "Kingsbay Estate",
URL buttons with an `example` for the dynamic one, quick-reply buttons for the
verification prompt and household invite). A template whose name already exists on
the WABA is **not** resubmitted; its current status is reported instead. One failing
template doesn't stop the others; the error is stored on its row.

**Desk view: WhatsApp Template Status** (search "WhatsApp Template Status"): one row
per template with status (PENDING / APPROVED / REJECTED / PAUSED…), category,
rejection reason, previous category, Meta ID, last checked, and the Estate Settings
field it feeds. Buttons: **Refresh from Meta** (list and form) and **Submit new
version** (form). Both are for Estate Administrator / System Manager only.

**Every 6 hours** (`sync_statuses`, cron `0 */6 * * *`):
- fetches each template's status from Meta and updates its row;
- **APPROVED (and Utility)** → fills the matching Estate Settings field with the name
  (only if the field is empty or holds an older version of the same template; a
  different name you typed yourself is left alone);
- **REJECTED**, or **re-categorised to anything but Utility** → emails
  support@kingsbayestate.com.ng with the reason / the old and new category, once per
  outcome. A re-categorised template is not auto-filled into Estate Settings.

**After a rejection:** open its row → *Submit new version*. It submits
`<name>_v2` (then `_v3`…) with the wording in the code, and the sync fills Estate
Settings once that version is approved (replacing the older version's name). Edit the
wording in `template_api.py` (and this document) first if the rejection was about it.

## Phase 4 templates

Utility, English (`en`), footer **Kingsbay Estate**. The four "Pay now" buttons are **dynamic**
URL buttons, `https://portal.kingsbayestate.com.ng/p/{{1}}`, where `{{1}}` is a pay-only token:
it opens that unit's pay page only, is valid for 7 days, works for several payments in that time,
and gives no access to the rest of the portal (that still needs `LOGIN`). An expired link reads
"This link has expired, send PAY on WhatsApp for a new one". Amounts have no kobo when whole
(₦16,000, not ₦16,000.00).

### 10. Pre-due reminder: `kingsbay_pre_due_reminder` (field *Pre-due reminder*)
```
Reminder from Kingsbay Estate: your charges of {{1}} for {{2}} fall due on {{3}}. Please pay before the due date using the button below.
```
{{1}} = total falling due **including LAWMA**, less any credit held (no reminder at all if credit covers it). {{2}} = month. {{3}} = due date. Samples: `₦23,000` · `November 2026` · `1 Dec 2026`. Button: dynamic `Pay now`.

### 11. Overdue notice: `kingsbay_overdue_notice` (field *Overdue notice*)
```
Notice from Kingsbay Estate: the account for {{1}} has unpaid estate charges (excluding LAWMA): {{2}}. The total owed is {{3}}. If this is not paid by {{4}}, estate services for your household will be withdrawn, including all access codes. Please pay using the button below.
```
{{2}} is one line, `; `-separated. Samples: `House 17, Unit 2` · `January 2027 ₦16,000; February 2027 ₦16,000` · `₦32,000` · `1 April 2027`. Button: dynamic `Pay now`.

### 12. Account suspended: `kingsbay_account_suspended_v2` (field *Account suspended*)
```
Notice from Kingsbay Estate: estate services for {{1}} have been withdrawn because the account has overdue estate charges (excluding LAWMA). All access codes for your household are cancelled and new ones cannot be created. Paying at least {{2}} restores your services. Please pay using the button below.
```
Samples: `House 17, Unit 2` · `₦24,000`. Button: dynamic `Pay now`. Submitted 14 Dec 2026. The first version,
`kingsbay_account_suspended`, also took the number of months owed; while the setting still names it, the code sends that
number.

### 13. Services restored: `kingsbay_services_restored` (field *Services restored*)
```
Update from Kingsbay Estate: estate services for {{1}} have been restored following your payment. The balance still owed is {{2}}. Access codes cancelled earlier are not restored, but you can create new ones.
```
Samples: `House 17, Unit 2` · `₦24,000`. Button: static `View account` → `https://portal.kingsbayestate.com.ng/my-estate`.

### 14. LAWMA reminder: `kingsbay_lawma_reminder` (field *LAWMA reminder*)
```
Reminder from Kingsbay Estate: your LAWMA fee for {{1}} ({{2}}) is unpaid. Please pay now, or LAWMA will not collect your waste this month. Use the button below to pay.
```
Samples: `October 2026` · `₦7,000`. Button: dynamic `Pay now`.

### 15. Credit running out: `kingsbay_credit_low` (field *Credit running out*)
```
Reminder from Kingsbay Estate: your account credit of {{1}} will not cover your charges of {{2}} due on {{3}}. Please top up at least {{4}} using the button below.
```
Sent **instead of** the pre-due reminder (never as well) in the last week of the month, to the Primary Resident and the Deputy, when the credit is more than zero but less than what falls due. No credit: the pre-due reminder. Credit covers it: nothing. {{1}} = current credit, {{2}} = total falling due including LAWMA, {{3}} = due date, {{4}} = shortfall. Samples: `₦10,000` · `₦23,000` · `1 Dec 2026` · `₦13,000`. Button: dynamic `Pay now`.

---

## Master switch and channels

- **Estate Settings → Automatic notifications enabled** is a master switch,
  **OFF by default**. While off, *no automatic notification* goes out on any
  channel (invoice, receipt, reminder, statement, issue update, levy notice,
  landlord escalation, estate-started verification prompt). Each is logged in
  **Estate Notification Log** as "Suppressed (notifications disabled)". Replies to
  resident commands, and the ADD invitation (the primary resident triggers it),
  are not affected.
- **Invoice, receipt, reminder/overdue, monthly statement → both channels:** the
  WhatsApp template (once its name is set) **and** an email copy with the PDF
  attached whenever the recipient has a real email address (never
  `@residents.invalid`). No template name yet → email only.
- **Issue update, levy notice, landlord escalation, verification and ADD prompts →
  WhatsApp first;** email only if WhatsApp isn't available or fails.
- One log row per channel; a failure on one channel doesn't block the other;
  duplicate protection (e.g. one reminder per period) is per channel.
- **Who receives what:** occupant-billed items → the unit's Primary Resident;
  owner-billed items → the Building owner (an owner-occupier gets both on one
  account); the monthly statement → each Primary Resident and each landlord with
  owner-billed activity or an outstanding balance. Household and Staff never get
  billing notices (only the issue update for a report they made). Former Residents
  get nothing automatic, even if they owe money.
- **General announcements** are *not* a WhatsApp template: they are a portal notice
  plus email (`notify.post_announcement`).

Links in templates and emails point to portal pages: `/my-estate/pay`,
`/my-estate/receipt/<payment>` and `/my-estate/statement` (a Primary Resident sees
their unit's account, a landlord only their owner-billed items; anyone else's
record is refused).

---

## 3. Invoice issued

- **Name:** `kingsbay_invoice_issued`
- **Category:** Utility
- **Language:** English (en)
- **Body:**
```
Hello, a new invoice {{1}} for {{2}} has been issued on your Kingsbay Estate account. Payment is due on {{3}}. You can view and pay it using the button below.
```
- **Samples:** `{{1}}` = `ACC-SINV-2026-00123`  ·  `{{2}}` = `₦25,000.00`  ·  `{{3}}` = `30 Nov 2026`
- **Button 1:** Visit website · **Static** · Text `Pay now` · URL `https://portal.kingsbayestate.com.ng/my-estate/pay`
- **Footer:** `Kingsbay Estate`

## 4. Payment receipt

- **Name:** `kingsbay_payment_receipt`
- **Category:** Utility
- **Language:** English (en)
- **Body:**
```
We have recorded your payment of {{1}} on {{2}}, reference {{3}}. Thank you. You can view your receipt using the button below.
```
- **Samples:** `{{1}}` = `₦25,000.00`  ·  `{{2}}` = `12 Nov 2026`  ·  `{{3}}` = `TRF-77120345`
- **Button 1:** Visit website · **Dynamic** · Text `View receipt` · URL `https://portal.kingsbayestate.com.ng/my-estate/receipt/{{1}}`
  · URL sample: `https://portal.kingsbayestate.com.ng/my-estate/receipt/ACC-PAY-2026-00045`
- **Footer:** `Kingsbay Estate`

## 5. Payment reminder / overdue

- **Name:** `kingsbay_payment_reminder`
- **Category:** Utility
- **Language:** English (en)
- **Body:**
```
Reminder: invoice {{1}} for {{2}} has a due date of {{3}} and is not yet fully paid. Please make payment using the link below.
```
- **Samples:** `{{1}}` = `ACC-SINV-2026-00123`  ·  `{{2}}` = `₦25,000.00`  ·  `{{3}}` = `30 Nov 2026`
- **Button 1:** Visit website · **Static** · Text `Pay now` · URL `https://portal.kingsbayestate.com.ng/my-estate/pay`
- **Footer:** `Kingsbay Estate`

> One wording covers "due soon" and "overdue"; `{{2}}` is the amount still outstanding.

## 1. Number confirmation (replaces `kingsbay_verification_prompt`)

Meta reclassified the old `kingsbay_verification_prompt` as **Marketing**, so it is retired (no longer
used, and deleted in WhatsApp Manager). Its replacement states a fact about the resident record and what
happens until the number is confirmed, which is what makes it a Utility message.

- **Name:** `kingsbay_number_confirmation`
- **Category:** Utility
- **Language:** English (en)
- **Body:**
```
Account update from Kingsbay Estate: this WhatsApp number has been added to the resident record of {{1}}, {{2}}. Reply YES to confirm it is your number, or NO if it is not. This number will not receive estate notices or access codes until it is confirmed.
```
- **Samples:** `{{1}}` = `Gabriel Adeyemo`  ·  `{{2}}` = `House 17, Unit 2`
- **Button 1:** Quick reply · Text `YES`
- **Button 2:** Quick reply · Text `NO`
- **Footer:** `Kingsbay Estate Office`

> **How it is sent.** Inside the 24-hour window (the normal case: the person has just messaged the estate
> line) the prompt goes as a **free-form interactive message** with the same wording and YES / NO reply
> buttons and the same footer, so no template is involved. The template is used only when the office
> starts verification outside the window (`notify.send_verification_prompt`). A tap on either button, from
> either kind of message, and typed YES / NO all do exactly the same thing (the code recognises the
> button payload `YES` / `NO` and the interactive reply id). The wording lives once, in
> `whatsapp/prompts.py`, and is checked against the template body by a test.
> If Meta reclassifies this template too, do not resubmit variations: tell the estate manager.
>
> **When it is sent without the person messaging first (never held by the notifications master switch).**
> 1. **Onboard Resident:** right after the occupant is saved, the prompt goes to the new number (the template, since a new number is outside the window).
> 2. **A Contact's mobile number really changes** (`whatsapp/verification.py: on_contact_update`): that person's active occupancies are set to unverified, any pending prompt or denial for the old number is ended, and one prompt goes to the new number. The old number can no longer use commands.
>
> Nothing is sent by a plain Contact insert (the loaders), a same-number save, patches, migrate, install or imports, a blocked number, a Contact with no mobile number, or a Contact with no active occupancy. Deploying or migrating never sends to existing unverified residents: they get the prompt when they message in.

## 2. Household invite

- **Name:** `kingsbay_household_invite`
- **Category:** Utility
- **Language:** English (en)
- **Body:**
```
Hello, {{1}} has added you to the household of {{2}} on the Kingsbay Estate WhatsApp line. To confirm this is your number, tap Confirm or reply HI. If this is a mistake, you can ignore it.
```
- **Samples:** `{{1}}` = `Ngozi`  ·  `{{2}}` = `Block A, Flat 4`
- **Button 1:** Quick reply · Text `Confirm`
- **Footer:** `Kingsbay Estate`

> A tap on Confirm is treated exactly like typed HI (payload `HI`).

## 6. Landlord escalation

- **Name:** `kingsbay_landlord_overdue`
- **Category:** Utility
- **Language:** English (en)
- **Body:**
```
Notice from Kingsbay Estate: the account for {{1}} in your property is overdue. Please contact the estate office for details.
```
- **Samples:** `{{1}}` = `Block A, Flat 4`
- **Buttons:** none
- **Footer:** `Kingsbay Estate`

> Unit only: no amounts, no resident details.

## 7. Issue update

- **Name:** `kingsbay_issue_update`
- **Category:** Utility
- **Language:** English (en)
- **Body:**
```
Your report {{1}} is now {{2}}. If anything is still wrong, reply to this message or contact the estate office.
```
- **Samples:** `{{1}}` = `ISS-2026-00017`  ·  `{{2}}` = `Resolved`
- **Buttons:** none
- **Footer:** `Kingsbay Estate`

## 8. Monthly statement available

- **Name:** `kingsbay_monthly_statement`
- **Category:** Utility
- **Language:** English (en)
- **Body:**
```
Your Kingsbay Estate statement for {{1}} is now available. Use the button below to view it.
```
- **Samples:** `{{1}}` = `October 2026`
- **Button 1:** Visit website · **Static** · Text `View statement` · URL `https://portal.kingsbayestate.com.ng/my-estate/statement`
- **Footer:** `Kingsbay Estate`

## 9. Levy notice

- **Name:** `kingsbay_levy_notice`
- **Category:** Utility
- **Language:** English (en)
- **Body:**
```
A new levy has been approved for your estate: {{1}}, at {{2}} per unit. It will be invoiced on {{3}}. For questions, please contact the estate office.
```
- **Samples:** `{{1}}` = `New gatehouse construction`  ·  `{{2}}` = `₦15,000`  ·  `{{3}}` = `1 Dec 2026`
- **Buttons:** none
- **Footer:** `Kingsbay Estate`

> Sent by an Estate Administrator through `estate_ops.whatsapp.notify.send_levy_notice`
> (company, levy, amount per unit, invoice date), from a Levy Run or by hand.
> Estate Settings field: *Levy notice (template name)*.

---

## Submission tips

- If Meta re-categorises one as Marketing, appeal it as Utility (a transactional
  notice about the recipient's own account); don't reword it promotionally.
- Template names can't be edited after creation; to change wording create `…_v2`
  and put the new name in Estate Settings.
- Variables can't start or end a body or sit next to each other; every body above
  respects that. Variable values can't contain line breaks; the code collapses them.

## How sending works (code)

- `estate_ops/whatsapp/notify.py` holds one function per message and the `send()`
  core (master switch → former-resident check → WhatsApp → email). Nothing raises
  into an invoice/payment/issue save; sends are queued after commit.
- **Estate Notification Log** records every attempt per channel (Sent / Failed /
  Skipped / Suppressed). It stores the template name and channel, never message text.
- Wiring is in `hooks.py` (`Sales Invoice`, `Payment Entry`, `Issue` doc events,
  `daily` reminders, `monthly` statements).


**Issue update (#7)** also carries the issue link (`/i/<token>`, 7 days, opens that issue only): for a reply from the desk `{{2}}` = `Replied. Read the reply here: <link>`; for Resolved, `Resolved. You can confirm or reopen it here: <link>` (the template itself is unchanged).

### 16. Role change: `kingsbay_role_change` (field *Role change*)

Utility, English, footer "Kingsbay Estate", no buttons.

```
Update from Kingsbay Estate: your role for {{1}} is now {{2}}. {{3}} Reply HELP to see what you can do.
```

{{1}} = unit address. {{2}} = new role (Primary Resident / Deputy / Household). {{3}} = one-line explanation. Samples: `House 17, Unit 2` · `Deputy` · `You can now manage the household and pay bills.` Used only outside the 24-hour window (inside it the same sentence goes as free text).

`{{3}}` by case: Deputy appointed: "You can now manage the household and pay bills." · New Primary Resident: "You now manage the household, its bills and its access codes." · Former Primary Resident demoted to Deputy: "You can still manage the household and pay bills, but you are no longer the primary resident." · Household (Deputy removed): "You are still part of the household, but you no longer manage it."


### 17. Visitor pass used: `kingsbay_visitor_pass_used` (field *Visitor pass used*)

Utility, English, footer "Kingsbay Estate", no buttons. **Not yet approved: send nothing by template until it shows Active** (free text inside the 24-hour window works without it).

```
Update on the visitor pass you created for {{1}}: entry was confirmed at {{2}} on {{3}} by {{4}}. This pass has now expired.
```

{{1}} = the visitor name the issuer typed. {{2}} = the gate ("the estate gate" when unknown). {{3}} = date and time, Lagos ("24 Nov, 8:15 AM"). {{4}} = the guard, first name and last initial ("Musa A."). Samples: `Tunde` · `Main Gate` · `24 Nov, 8:15 AM` · `Musa A.`

Used for a **Standard** code, and for the **final use of a Special code** (nothing left on it).

### 18. Visitor pass check-in: `kingsbay_visitor_pass_checkin` (field *Visitor pass check-in*)

Utility, English, footer "Kingsbay Estate", no buttons. Same rule: nothing goes by this template until it shows Active.

```
Update on the visitor pass you created for {{1}}: entry for {{2}} was confirmed at {{3}} on {{4}} by {{5}}. {{6}} left on this pass.
```

{{1}} = the visitor. {{2}} = who entered this time, "1 person" or "n people". {{3}} = the gate. {{4}} = date and time (Lagos). {{5}} = the guard ("Musa A."). {{6}} = the entries left, "1 entry" or "n entries". Samples: `Tunde` · `2 people` · `Main Gate` · `24 Nov, 8:15 AM` · `Musa A.` · `2 entries`

Used for a **Special code that still has uses left** after this entry.

**No access code in either template.** Meta read "access code" as a one-time passcode and classed the earlier wording as Authentication. Do not use the Authentication category; these are Utility, a post-event notice to the issuer. The masked code stays in the free-text notice only.

Both go to the issuer of the code (the Contact who requested it) when the guard confirms an entry, only if that person is still an active, verified occupant and the estate switch `notify_issuer_on_checkin` is on. **Inside the 24-hour window** the issuer gets free text instead, with the masked code: "Kingsbay Estate gate update: {{1}} was checked in with your access code {{2}} at {{3}} on {{4}}, cleared by {{5}}. {{6}} Reply CODES to see your active codes." (a Special code's visitor reads "Plumbers (3 people)"). Never sent for desk-issued codes. Not held by the notifications master switch. No email fallback. As for the other templates, approval fills the Estate Settings field.

**Retired, left rejected (never used):** `kingsbay_code_checkin` (one template for both cases), `kingsbay_code_used` and `kingsbay_code_checkin_special`. Meta rejected all three as INCORRECT_CATEGORY (the last two: ids 961730110152598 and 1449012114073146, 24 Nov 2026; `kingsbay_code_used` reviewed as Authentication). Their tracking rows, if present and not approved, are removed by a patch. **Status:** the two replacements are listed in the history below with the result of their submission.


### 19. Access hold placed: `kingsbay_access_hold` (field *access hold placed*)

Utility, English, footer "Kingsbay Estate", no buttons. To the Primary Resident and the Deputy; email if the template is not yet approved. Set off by a person, so not held by the master switch.

```
Notice from Kingsbay Estate: the access-code service for {{1}} has been placed on hold at the request of {{2}}. Please contact them to restore it.
```

### 20. Hold lifted, awaiting payment: `kingsbay_access_hold_payment`

```
Update from Kingsbay Estate: the hold on the access-code service for {{1}} has been lifted. The service will be restored once this month's access-code invoice of {{2}} is paid. Send PAY to pay now.
```

### 21. Service restored: `kingsbay_access_hold_lifted_v2` (second wording, release 16-2026-12-06a)

**Status: `kingsbay_access_hold_lifted_v2` is Active (approved, Utility, English).** Production Estate Settings (`wa_template_access_hold_lifted`) already points at `_v2`; no code change is needed. The first name, `kingsbay_access_hold_lifted` (version 1), was rejected by Meta and is not used.

```
Kingsbay Estate account update: the access hold on {{1}} was lifted on {{2}}. The gate entry service for this unit is active again. Passes cancelled during the hold remain cancelled.
```

{{1}} = unit address. {{2}} = the date the hold was lifted (Lagos), e.g. "5 Dec 2026".

Release `16-2026-12-05b` carried the first wording ("... the access-code service for {{1}} has been restored. You can create new access codes now ..."), which Meta rejected (INCORRECT_CATEGORY); until then the notice goes by email.

## Phase 2 templates (move-out clearance and change of ownership)

All Utility, English, footer "Kingsbay Estate", no buttons. Submitted through the API (`submit_pending`) after the release that carries them is live; until approved, the notice goes by free text or email.

### 22. `kingsbay_moveout_clearance_request`

The landlord, when a household move-out is started, and as the daily reminder.

```
Notice from Kingsbay Estate: {{1}} is due to move out of {{2}} on {{3}}. The household's outstanding balance is {{4}}. Any balance still unpaid on that date may be moved to your account as the owner. Send LOGIN to this number and confirm the move-out under My properties.
```

Samples: {{1}} = Ada Okafor; {{2}} = House 17, Unit 2; {{3}} = 31 Dec 2026; {{4}} = ₦16,000.

### 23. `kingsbay_moveout_cleared`

The Primary Resident, when the move-out is cleared.

```
Update from Kingsbay Estate: the move-out from {{1}} expected on {{2}} has been cleared. The estate office will complete it.
```

Samples: {{1}} = House 17, Unit 2; {{2}} = 31 Dec 2026.

### 24. `kingsbay_moveout_override_notice`

The landlord, when the Estate President overrides the clearance.

```
Notice from Kingsbay Estate: the move-out from {{1}} expected on {{2}} was cleared by the Estate President. The household's outstanding balance is {{3}}. Please contact the estate office with any question.
```

Samples: {{1}} = House 17, Unit 2; {{2}} = 31 Dec 2026; {{3}} = ₦16,000.

### 25. `kingsbay_moveout_debt_transfer`

The landlord, when an unpaid balance moves to their account.

```
Notice from Kingsbay Estate: an unpaid balance for {{1}} of {{2}} has been moved to your account following the tenant's move-out. Send BALANCE to see your account.
```

Samples: {{1}} = House 17, Unit 2; {{2}} = ₦16,000.

### 26. `kingsbay_ownership_change_submitted`

The former owner, on submitting a change of ownership.

```
Update from Kingsbay Estate: your change of ownership request for {{1}} was received on {{2}}. The estate office will review it and tell you the outcome.
```

Samples: {{1}} = House 17, Unit 2; {{2}} = 5 Dec 2026.

### 27. `kingsbay_ownership_change_approved`

The former owner, on approval.

```
Update from Kingsbay Estate: the change of ownership for {{1}} was approved on {{2}}. The new owner is now on record for this unit.
```

Samples: {{1}} = House 17, Unit 2; {{2}} = 5 Dec 2026.

### 28. `kingsbay_new_owner_welcome`

Each new owner, on approval.

```
Welcome to Kingsbay Estate. You are now on record as an owner of {{1}} from {{2}}. Send LOGIN to this number to see your account.
```

Samples: {{1}} = House 17, Unit 2; {{2}} = 5 Dec 2026.

### 29. `kingsbay_owner_changed_tenant_notice`

The tenant (Primary Resident), on approval.

```
Update from Kingsbay Estate: the owner of {{1}} has changed. Your household and your account with the estate stay as they are.
```

Samples: {{1}} = House 17, Unit 2.

## Wording that still says "(excluding LAWMA)" (LAWMA switched off)
Approved template bodies cannot be reworded without a resubmission, so with LAWMA switched off these two still carry the phrase
(the free-text/email copies drop it automatically). They are **listed, not resubmitted**:
* `overdue_notice` ("... has unpaid estate charges (excluding LAWMA): {{2}} ...")
* `account_suspended` ("... months of unpaid estate charges (excluding LAWMA) ...")
`lawma_reminder` is simply never sent while LAWMA is off. None of the templates uses the old dues names ("Estate Dues", "security dues").
