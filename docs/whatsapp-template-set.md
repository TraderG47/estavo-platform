# The generic estavo_* WhatsApp template set: DRAFT for Gabriel's review (decision 1)

Not submitted to Meta. Generated from `estate_ops/whatsapp/template_api.py` (`TEMPLATES`) on 19 Dec (templates 31 to 33 added 31 Dec); the code is the
source, so any wording change you make here is applied there and this file regenerated.

- **33 templates**, all category **Utility**, language **English (`en`)**, no header.
- Footer **Powered by ESTAVO** on every template except `estavo_number_confirmation` (footer "Estate office").
- On Flexsource's WABA these are **one shared pool** for every estate on it: neutral wording, no estate name in the text
  (the estate is known from the number the message comes from). An estate on its own WABA gets the same set.
- `{{1}}`, `{{2}}`… are Meta's variables. `{PORTAL}` in a button URL is the tenant's own portal address, filled in per
  site at submission.
- **Starter sets** (spec 5): an estate tenant gets all of them; a rental tenant gets the 12 marked R.

## Points to decide before submission

1. **LAWMA is Lagos-specific.** `estavo_lawma_reminder` and the words "(excluding LAWMA)" in `estavo_overdue_notice` and
   `estavo_account_suspended` name one Lagos agency. Proposal: `estavo_service_fee_reminder`, "Reminder: your {{1}} fee
   for {{2}} ({{3}}) is unpaid. Please pay now so that the service continues this month." and "(excluding separately
   billed services)" in the two notices. This also settles the phase 5 LAWMA rename leftover.
2. **A real-looking name as a sample.** `estavo_number_confirmation` uses "Gabriel Adeyemo" as its sample. Samples are
   seen by Meta's reviewers only, but I would use the fictional "Ada Okafor" as elsewhere.
3. **"Estate" wording for rental tenants.** Most of the R templates say "estate" ("your estate account", "Estate
   notice"). For rent-portal they read oddly. Options: accept it, or a parallel `estavo_rent_*` set for rental tenants.
4. **Pay buttons.** Three billing templates open `/my-estate/pay` (needs a login); the newer ones open a 7-day pay-only
   link `/p/{{1}}` (no login). Proposal: the pay-only link everywhere.
5. **Rental set without the number confirmation.** `estavo_number_confirmation` is not in the rental starter set, so a
   number staff add on rent-portal is never asked to confirm by template. Proposal: add it to the rental set.
6. **Internet and balance messages (31 Dec, templates 31 to 33).** Today these three go by e-mail only (Q68): the code
   has no WhatsApp mapping for them, so approving the templates changes nothing until that is wired. Decide: (a) is
   `estavo_internet_paused` sent by WhatsApp only when the pause is for unpaid estate dues (it carries the Pay button)?
   Other reasons stay on e-mail. (b) `estavo_current_balance` goes to every household once, when notifications are first
   switched on; a household that owes nothing gets "₦0.00" and the e-mail's "you owe nothing" wording stays on e-mail.
   (c) all three are estate set only; add `estavo_current_balance` to the rental set if rent-portal tenants should get it.
7. **After a rejection** the code resubmits the same template as `<name>_v2`, then `_v3`; nothing to decide now.

## Summary

| # | Name | Purpose | Variables | Button | R |
|---|------|---------|-----------|--------|---|
| 1 | `estavo_invoice_issued` | invoice issued | 3 | Pay now | R |
| 2 | `estavo_payment_receipt` | payment receipt | 3 | View receipt | R |
| 3 | `estavo_payment_reminder` | payment reminder | 3 | Pay now | R |
| 4 | `estavo_number_confirmation` | verification prompt | 2 | YES, NO |  |
| 5 | `estavo_household_invite` | household invite | 2 | Confirm | R |
| 6 | `estavo_landlord_overdue` | landlord escalation | 1 | - | R |
| 7 | `estavo_issue_update` | issue update | 2 | - | R |
| 8 | `estavo_monthly_statement` | monthly statement | 1 | View statement | R |
| 9 | `estavo_levy_notice` | levy notice | 3 | - |  |
| 10 | `estavo_pre_due_reminder` | pre due reminder | 3 | Pay now | R |
| 11 | `estavo_overdue_notice` | overdue notice | 4 | Pay now | R |
| 12 | `estavo_account_suspended` | account suspended | 2 | Pay now |  |
| 13 | `estavo_services_restored` | services restored | 2 | View account |  |
| 14 | `estavo_lawma_reminder` | lawma reminder | 2 | Pay now |  |
| 15 | `estavo_credit_low` | credit low | 4 | Pay now | R |
| 16 | `estavo_role_change` | role change | 3 | - | R |
| 17 | `estavo_visitor_pass_used` | visitor pass used | 4 | - |  |
| 18 | `estavo_visitor_pass_checkin` | visitor pass checkin | 6 | - |  |
| 19 | `estavo_access_hold` | access hold | 2 | - |  |
| 20 | `estavo_access_hold_payment` | access hold payment | 2 | - |  |
| 21 | `estavo_access_hold_lifted` | access hold lifted | 2 | - |  |
| 22 | `estavo_moveout_clearance_request` | moveout clearance request | 4 | - |  |
| 23 | `estavo_moveout_cleared` | moveout cleared | 2 | - |  |
| 24 | `estavo_moveout_override_notice` | moveout override notice | 3 | - |  |
| 25 | `estavo_moveout_debt_transfer` | moveout debt transfer | 2 | - |  |
| 26 | `estavo_ownership_change_submitted` | ownership change submitted | 2 | - |  |
| 27 | `estavo_ownership_change_approved` | ownership change approved | 2 | - |  |
| 28 | `estavo_new_owner_welcome` | new owner welcome | 2 | - |  |
| 29 | `estavo_owner_changed_tenant_notice` | owner changed tenant notice | 1 | - |  |
| 30 | `estavo_new_notice` | new notice | 1 | Read notice | R |
| 31 | `estavo_internet_paused` | internet paused | 2 | Pay now |  |
| 32 | `estavo_internet_restored` | internet back | 1 | - |  |
| 33 | `estavo_current_balance` | current balance | 2 | Pay now |  |

## Templates

### 1. `estavo_invoice_issued`

- Category: Utility. Language: en. Starter set: estate and rental.
- Body:

  > Hello, a new invoice {{1}} for {{2}} has been issued on your estate account. Payment is due on {{3}}. You can view and pay it using the button below.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | invoice number | ACC-SINV-2026-00123 |
  | `{{2}}` | invoice amount | ₦25,000.00 |
  | `{{3}}` | due date | 30 Nov 2026 |
- Buttons: URL "Pay now" → `{PORTAL}/my-estate/pay`
- Footer: Powered by ESTAVO

### 2. `estavo_payment_receipt`

- Category: Utility. Language: en. Starter set: estate and rental.
- Body:

  > We have recorded your payment of {{1}} on {{2}}, reference {{3}}. Thank you. You can view your receipt using the button below.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | amount paid | ₦25,000.00 |
  | `{{2}}` | payment date | 12 Nov 2026 |
  | `{{3}}` | payment reference | TRF-77120345 |
- Buttons: URL "View receipt" → `{PORTAL}/my-estate/receipt/{{1}}`
- Footer: Powered by ESTAVO

### 3. `estavo_payment_reminder`

- Category: Utility. Language: en. Starter set: estate and rental.
- Body:

  > Reminder: invoice {{1}} for {{2}} has a due date of {{3}} and is not yet fully paid. Please make payment using the link below.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | invoice number | ACC-SINV-2026-00123 |
  | `{{2}}` | amount outstanding | ₦25,000.00 |
  | `{{3}}` | due date | 30 Nov 2026 |
- Buttons: URL "Pay now" → `{PORTAL}/my-estate/pay`
- Footer: Powered by ESTAVO

### 4. `estavo_number_confirmation`

- Category: Utility. Language: en. Starter set: estate.
- Body:

  > Account update: this WhatsApp number has been added to the resident record of {{1}}, {{2}}. Reply YES to confirm it is your number, or NO if it is not. This number will not receive estate notices or access codes until it is confirmed.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | resident's name | Gabriel Adeyemo |
  | `{{2}}` | unit address | House 17, Unit 2 |
- Buttons: QUICK_REPLY "YES"; QUICK_REPLY "NO"
- Footer: Estate office

### 5. `estavo_household_invite`

- Category: Utility. Language: en. Starter set: estate and rental.
- Body:

  > Hello, {{1}} has added you to the household of {{2}} on the estate's WhatsApp line. To confirm this is your number, tap Confirm or reply HI. If this is a mistake, you can ignore it.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | name of the person who added them | Ngozi |
  | `{{2}}` | unit address | Block A, Flat 4 |
- Buttons: QUICK_REPLY "Confirm"
- Footer: Powered by ESTAVO

### 6. `estavo_landlord_overdue`

- Category: Utility. Language: en. Starter set: estate and rental.
- Body:

  > Estate notice: the account for {{1}} in your property is overdue. Please contact the estate office for details.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | unit address | Block A, Flat 4 |
- Footer: Powered by ESTAVO

### 7. `estavo_issue_update`

- Category: Utility. Language: en. Starter set: estate and rental.
- Body:

  > Your report {{1}} is now {{2}}. If anything is still wrong, reply to this message or contact the estate office.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | issue reference | ISS-2026-00017 |
  | `{{2}}` | new status | Resolved |
- Footer: Powered by ESTAVO

### 8. `estavo_monthly_statement`

- Category: Utility. Language: en. Starter set: estate and rental.
- Body:

  > Your estate statement for {{1}} is now available. Use the button below to view it.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | statement month | October 2026 |
- Buttons: URL "View statement" → `{PORTAL}/my-estate/statement`
- Footer: Powered by ESTAVO

### 9. `estavo_levy_notice`

- Category: Utility. Language: en. Starter set: estate.
- Body:

  > A new levy has been approved for your estate: {{1}}, at {{2}} per unit. It will be invoiced on {{3}}. For questions, please contact the estate office.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | levy description | New gatehouse construction |
  | `{{2}}` | amount per unit | ₦15,000 |
  | `{{3}}` | invoice date | 1 Dec 2026 |
- Footer: Powered by ESTAVO

### 10. `estavo_pre_due_reminder`

- Category: Utility. Language: en. Starter set: estate and rental.
- Body:

  > Reminder: your charges of {{1}} for {{2}} fall due on {{3}}. Please pay before the due date using the button below.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | amount due | ₦23,000 |
  | `{{2}}` | billing period | November 2026 |
  | `{{3}}` | due date | 1 Dec 2026 |
- Buttons: URL "Pay now" → `{PORTAL}/p/{{1}}`
- Footer: Powered by ESTAVO

### 11. `estavo_overdue_notice`

- Category: Utility. Language: en. Starter set: estate and rental.
- Body:

  > Estate notice: the account for {{1}} has unpaid estate charges (excluding LAWMA): {{2}}. The total owed is {{3}}. If this is not paid by {{4}}, estate services for your household will be withdrawn, including all access codes. Please pay using the button below.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | unit address | House 17, Unit 2 |
  | `{{2}}` | unpaid periods with amounts | January 2027 ₦16,000; February 2027 ₦16,000 |
  | `{{3}}` | total owed | ₦32,000 |
  | `{{4}}` | deadline before services are withdrawn | 1 April 2027 |
- Buttons: URL "Pay now" → `{PORTAL}/p/{{1}}`
- Footer: Powered by ESTAVO

### 12. `estavo_account_suspended`

- Category: Utility. Language: en. Starter set: estate.
- Body:

  > Estate notice: estate services for {{1}} have been withdrawn because the account has overdue estate charges (excluding LAWMA). All access codes for your household are cancelled and new ones cannot be created. Paying at least {{2}} restores your services. Please pay using the button below.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | unit address | House 17, Unit 2 |
  | `{{2}}` | minimum payment that restores services | ₦24,000 |
- Buttons: URL "Pay now" → `{PORTAL}/p/{{1}}`
- Footer: Powered by ESTAVO

### 13. `estavo_services_restored`

- Category: Utility. Language: en. Starter set: estate.
- Body:

  > Estate update: estate services for {{1}} have been restored following your payment. The balance still owed is {{2}}. Access codes cancelled earlier are not restored, but you can create new ones.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | unit address | House 17, Unit 2 |
  | `{{2}}` | balance still owed | ₦24,000 |
- Buttons: URL "View account" → `{PORTAL}/my-estate`
- Footer: Powered by ESTAVO

### 14. `estavo_lawma_reminder`

- Category: Utility. Language: en. Starter set: estate.
- Body:

  > Reminder: your LAWMA fee for {{1}} ({{2}}) is unpaid. Please pay now, or LAWMA will not collect your waste this month. Use the button below to pay.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | billing month | October 2026 |
  | `{{2}}` | fee amount | ₦7,000 |
- Buttons: URL "Pay now" → `{PORTAL}/p/{{1}}`
- Footer: Powered by ESTAVO

### 15. `estavo_credit_low`

- Category: Utility. Language: en. Starter set: estate and rental.
- Body:

  > Reminder: your account credit of {{1}} will not cover your charges of {{2}} due on {{3}}. Please top up at least {{4}} using the button below.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | credit balance | ₦10,000 |
  | `{{2}}` | charges due | ₦23,000 |
  | `{{3}}` | due date | 1 Dec 2026 |
  | `{{4}}` | minimum top-up | ₦13,000 |
- Buttons: URL "Pay now" → `{PORTAL}/p/{{1}}`
- Footer: Powered by ESTAVO

### 16. `estavo_role_change`

- Category: Utility. Language: en. Starter set: estate and rental.
- Body:

  > Estate update: your role for {{1}} is now {{2}}. {{3}} Reply HELP to see what you can do.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | unit address | House 17, Unit 2 |
  | `{{2}}` | new role | Deputy |
  | `{{3}}` | one sentence on what the role can do | You can now manage the household and pay bills. |
- Footer: Powered by ESTAVO

### 17. `estavo_visitor_pass_used`

- Category: Utility. Language: en. Starter set: estate.
- Body:

  > Update on the visitor pass you created for {{1}}: entry was confirmed at {{2}} on {{3}} by {{4}}. This pass has now expired.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | visitor name | Tunde |
  | `{{2}}` | gate | Main Gate |
  | `{{3}}` | date and time | 24 Nov, 8:15 AM |
  | `{{4}}` | guard who confirmed entry | Musa A. |
- Footer: Powered by ESTAVO

### 18. `estavo_visitor_pass_checkin`

- Category: Utility. Language: en. Starter set: estate.
- Body:

  > Update on the visitor pass you created for {{1}}: entry for {{2}} was confirmed at {{3}} on {{4}} by {{5}}. {{6}} left on this pass.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | visitor name | Tunde |
  | `{{2}}` | party size | 2 people |
  | `{{3}}` | gate | Main Gate |
  | `{{4}}` | date and time | 24 Nov, 8:15 AM |
  | `{{5}}` | guard who confirmed entry | Musa A. |
  | `{{6}}` | entries left | 2 entries |
- Footer: Powered by ESTAVO

### 19. `estavo_access_hold`

- Category: Utility. Language: en. Starter set: estate.
- Body:

  > Estate notice: the access-code service for {{1}} has been placed on hold at the request of {{2}}. Please contact them to restore it.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | unit address | Block 3, Flat 4 |
  | `{{2}}` | who asked for the hold | the building management |
- Footer: Powered by ESTAVO

### 20. `estavo_access_hold_payment`

- Category: Utility. Language: en. Starter set: estate.
- Body:

  > Estate update: the hold on the access-code service for {{1}} has been lifted. The service will be restored once this month's access-code invoice of {{2}} is paid. Send PAY to pay now.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | unit address | Block 3, Flat 4 |
  | `{{2}}` | access-code invoice amount | ₦400 |
- Footer: Powered by ESTAVO

### 21. `estavo_access_hold_lifted`

- Category: Utility. Language: en. Starter set: estate.
- Body:

  > Estate account update: the access hold on {{1}} was lifted on {{2}}. The gate entry service for this unit is active again. Passes cancelled during the hold remain cancelled.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | unit address | Block 3, Flat 4 |
  | `{{2}}` | date lifted | 5 Dec 2026 |
- Footer: Powered by ESTAVO

### 22. `estavo_moveout_clearance_request`

- Category: Utility. Language: en. Starter set: estate.
- Body:

  > Estate notice: {{1}} is due to move out of {{2}} on {{3}}. The household's outstanding balance is {{4}}. Any balance still unpaid on that date may be moved to your account as the owner. Send LOGIN to this number and confirm the move-out under My properties.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | resident moving out | Ada Okafor |
  | `{{2}}` | unit address | House 17, Unit 2 |
  | `{{3}}` | move-out date | 31 Dec 2026 |
  | `{{4}}` | household's outstanding balance | ₦16,000 |
- Footer: Powered by ESTAVO

### 23. `estavo_moveout_cleared`

- Category: Utility. Language: en. Starter set: estate.
- Body:

  > Estate update: the move-out from {{1}} expected on {{2}} has been cleared. The estate office will complete it.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | unit address | House 17, Unit 2 |
  | `{{2}}` | move-out date | 31 Dec 2026 |
- Footer: Powered by ESTAVO

### 24. `estavo_moveout_override_notice`

- Category: Utility. Language: en. Starter set: estate.
- Body:

  > Estate notice: the move-out from {{1}} expected on {{2}} was cleared by the Estate President. The household's outstanding balance is {{3}}. Please contact the estate office with any question.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | unit address | House 17, Unit 2 |
  | `{{2}}` | move-out date | 31 Dec 2026 |
  | `{{3}}` | household's outstanding balance | ₦16,000 |
- Footer: Powered by ESTAVO

### 25. `estavo_moveout_debt_transfer`

- Category: Utility. Language: en. Starter set: estate.
- Body:

  > Estate notice: an unpaid balance for {{1}} of {{2}} has been moved to your account following the tenant's move-out. Send BALANCE to see your account.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | unit address | House 17, Unit 2 |
  | `{{2}}` | balance moved to the owner | ₦16,000 |
- Footer: Powered by ESTAVO

### 26. `estavo_ownership_change_submitted`

- Category: Utility. Language: en. Starter set: estate.
- Body:

  > Estate update: your change of ownership request for {{1}} was received on {{2}}. The estate office will review it and tell you the outcome.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | unit address | House 17, Unit 2 |
  | `{{2}}` | date received | 5 Dec 2026 |
- Footer: Powered by ESTAVO

### 27. `estavo_ownership_change_approved`

- Category: Utility. Language: en. Starter set: estate.
- Body:

  > Estate update: the change of ownership for {{1}} was approved on {{2}}. The new owner is now on record for this unit.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | unit address | House 17, Unit 2 |
  | `{{2}}` | date approved | 5 Dec 2026 |
- Footer: Powered by ESTAVO

### 28. `estavo_new_owner_welcome`

- Category: Utility. Language: en. Starter set: estate.
- Body:

  > Welcome to the estate. You are now on record as an owner of {{1}} from {{2}}. Send LOGIN to this number to see your account.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | unit address | House 17, Unit 2 |
  | `{{2}}` | ownership start date | 5 Dec 2026 |
- Footer: Powered by ESTAVO

### 29. `estavo_owner_changed_tenant_notice`

- Category: Utility. Language: en. Starter set: estate.
- Body:

  > Estate update: the owner of {{1}} has changed. Your household and your account with the estate stay as they are.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | unit address | House 17, Unit 2 |
- Footer: Powered by ESTAVO

### 30. `estavo_new_notice`

- Category: Utility. Language: en. Starter set: estate and rental.
- Body:

  > Your estate has posted a new notice for you: {{1}}. Tap below to read it.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | notice title | Water supply maintenance on Saturday |
- Buttons: URL "Read notice" → `{PORTAL}/n/{{1}}`
- Footer: Powered by ESTAVO

### 31. `estavo_internet_paused`

- Category: Utility. Language: en. Starter set: estate.
- Body:

  > Internet notice: the internet service for {{1}} has been paused. {{2}} Use the button below to pay.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | unit address | House 17, Unit 2 |
  | `{{2}}` | one sentence giving the reason and the amount owed | Your estate account has an unpaid balance of ₦24,000. |
- Buttons: URL "Pay now" → `{PORTAL}/p/{{1}}`
- Footer: Powered by ESTAVO

### 32. `estavo_internet_restored`

- Category: Utility. Language: en. Starter set: estate.
- Body:

  > Internet update: the internet service for {{1}} is back on. Thank you.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | unit address | House 17, Unit 2 |
- Footer: Powered by ESTAVO

### 33. `estavo_current_balance`

- Category: Utility. Language: en. Starter set: estate.
- Body:

  > Estate update: the current balance on your account for {{1}} is {{2}}. Use the button below to pay any amount owed.

- Variables:

  | Var | Meaning | Sample |
  |-----|---------|--------|
  | `{{1}}` | unit address | House 17, Unit 2 |
  | `{{2}}` | balance owed | ₦24,000 |
- Buttons: URL "Pay now" → `{PORTAL}/p/{{1}}`
- Footer: Powered by ESTAVO
