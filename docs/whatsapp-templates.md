# WhatsApp message templates (submit in WhatsApp Manager)

Nine templates, all **Utility**, **English (`en`)**. Create each in WhatsApp
Manager → Message templates → Create template. Copy the fields exactly as
shown; the placeholders `{{1}}`, `{{2}}`… are Meta's own variable syntax.

For every template: *Header* none, *Footer* `Kingsbay Estate`. Paste the
**sample** values into the "Add sample" boxes (Meta requires one per variable).

Once a template shows **Active**, paste its name into the matching
**Estate Settings** field (WhatsApp message templates section). Until a
field is filled in, that message is sent by **email** instead (placeholder
`@residents.invalid` addresses are never mailed, see `docs/placeholder-emails.md`).

| # | Name | Category | Estate Settings field | Sent when |
|---|------|----------|-----------------------|-----------|
| 1 | `kingsbay_verification_prompt` | Utility | Verification prompt | `notify.send_verification_prompt` (proactive prompt, see note) |
| 2 | `kingsbay_household_invite` | Utility | Household ADD invitation | primary resident sends `ADD` |
| 3 | `kingsbay_invoice_issued` | Utility | Invoice issued | Sales Invoice submitted |
| 4 | `kingsbay_payment_receipt` | Utility | Payment receipt | Payment Entry (Receive) submitted |
| 5 | `kingsbay_payment_reminder` | Utility | Payment reminder / overdue | daily: due within 3 days (once), overdue (weekly) |
| 6 | `kingsbay_landlord_overdue` | Utility | Landlord escalation | daily: a unit becomes Suspended |
| 7 | `kingsbay_issue_update` | Utility | Issue update | Issue set to Resolved or Closed |
| 8 | `kingsbay_monthly_statement` | Utility | Monthly statement available | monthly, 1st, to each primary resident |
| 9 | `kingsbay_estate_notice` | Utility | Estate announcement / levy notice | Estate Manager calls `estate_ops.whatsapp.notify.send_announcement` |

Rules baked into every body: short, factual, no promotion, no full phone
numbers, no access codes, nothing about anyone but the recipient (the landlord
message carries only the unit).

---

## 1. Verification prompt

- **Name:** `kingsbay_verification_prompt`
- **Category:** Utility
- **Language:** English (en)
- **Body:**
```
Hello from Kingsbay Estate. Are you {{1}} of {{2}}? Reply YES or NO.
```
- **Samples:** `{{1}}` = `Ada`  ·  `{{2}}` = `Block A, Flat 4`
- **Buttons:** none (the reply is read as plain text YES / NO)
- **Footer:** `Kingsbay Estate`

> Note: the normal verification prompt is a reply to the resident's own
> message (inside WhatsApp's 24h window) and goes as plain text. The template
> is for a prompt the estate starts itself; code: `notify.send_verification_prompt(row)`.
> Meta classifies "confirm your identity" as Utility here because no code is
> sent; Authentication is only for one-time passcodes.

## 2. Household ADD invitation

- **Name:** `kingsbay_household_invite`
- **Category:** Utility
- **Language:** English (en)
- **Body:**
```
Hello, {{1}} has added you to the household of {{2}} on the Kingsbay Estate WhatsApp line. To confirm this is your number, reply HI to this message. If this is a mistake, you can ignore it.
```
- **Samples:** `{{1}}` = `Ngozi`  ·  `{{2}}` = `Block A, Flat 4`
- **Buttons:** none
- **Footer:** `Kingsbay Estate`

## 3. Invoice issued

- **Name:** `kingsbay_invoice_issued`
- **Category:** Utility
- **Language:** English (en)
- **Body:**
```
A new invoice {{1}} for {{2}} has been issued on your account. It is due on {{3}}.
```
- **Samples:** `{{1}}` = `ACC-SINV-2026-00123`  ·  `{{2}}` = `₦25,000.00`  ·  `{{3}}` = `30 Nov 2026`
- **Button 1:** Visit website · Type **Static** · Text `Pay now` · URL `https://portal.kingsbayestate.com.ng/my-estate/pay`
- **Footer:** `Kingsbay Estate`

## 4. Payment receipt

- **Name:** `kingsbay_payment_receipt`
- **Category:** Utility
- **Language:** English (en)
- **Body:**
```
We have recorded your payment of {{1}} on {{2}}. Reference: {{3}}. Thank you.
```
- **Samples:** `{{1}}` = `₦25,000.00`  ·  `{{2}}` = `12 Nov 2026`  ·  `{{3}}` = `TRF-77120345`
- **Button 1:** Visit website · Type **Dynamic** · Text `View receipt` · URL `https://portal.kingsbayestate.com.ng/printview?doctype=Payment%20Entry&name={{1}}`
  · URL sample: `https://portal.kingsbayestate.com.ng/printview?doctype=Payment%20Entry&name=ACC-PAY-2026-00045`
- **Footer:** `Kingsbay Estate`

> The code fills the button's `{{1}}` with the Payment Entry ID. The link
> needs the resident to be logged in to the portal (it shows their own
> receipt only); check it opens correctly for a resident account before
> relying on it, and tell me if you'd rather have a dedicated `/my-estate`
> receipt page.

## 5. Payment reminder / overdue

- **Name:** `kingsbay_payment_reminder`
- **Category:** Utility
- **Language:** English (en)
- **Body:**
```
Reminder: invoice {{1}} for {{2}} has a due date of {{3}} and is not yet fully paid. Please make payment using the link below.
```
- **Samples:** `{{1}}` = `ACC-SINV-2026-00123`  ·  `{{2}}` = `₦25,000.00`  ·  `{{3}}` = `30 Nov 2026`
- **Button 1:** Visit website · Type **Static** · Text `Pay now` · URL `https://portal.kingsbayestate.com.ng/my-estate/pay`
- **Footer:** `Kingsbay Estate`

> One wording covers both "due soon" and "overdue" so a single approval does
> both. `{{2}}` is the amount still outstanding.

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

> Unit only: no amounts, no resident name. Estate Settings field: *Landlord
> escalation (template name)*, under "Escalation to landlord" (the existing field).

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
- **Button 1:** Visit website · Type **Static** · Text `View statement` · URL `https://portal.kingsbayestate.com.ng/my-estate`
- **Footer:** `Kingsbay Estate`

> The link opens the resident's portal dashboard (no separate statement page
> exists yet). They can also send STATEMENT to get the PDF.

## 9. Estate announcement / levy notice

- **Name:** `kingsbay_estate_notice`
- **Category:** Utility
- **Language:** English (en)
- **Body:**
```
Estate notice: {{1}}. Details: {{2}}. For questions, please contact the estate office.
```
- **Samples:** `{{1}}` = `New security levy approved`  ·  `{{2}}` = `A levy of ₦15,000 per unit was approved at the residents' meeting on 28 Oct 2026 and will be invoiced on 1 Dec 2026`
- **Buttons:** none
- **Footer:** `Kingsbay Estate`

> Keep announcements informational (a decision taken, a date, an amount).
> Offers, discounts or "special" wording get re-classified as Marketing by
> Meta. Variables can't contain line breaks; the code collapses them.

---

## Submission tips

- If Meta re-categorises one as Marketing, appeal it as Utility (it's a
  transactional notice about the recipient's own account) rather than
  rewording it promotionally.
- Template names can't be edited after creation; to change wording create
  `…_v2` and put the new name in Estate Settings.
- Variables can't start or end the body and can't be adjacent; every body
  above already respects that.

## How sending works (code)

- `estate_ops/whatsapp/notify.py` holds one function per message and the
  `send()` core: approved template if the Estate Settings field is set, else
  (or if WhatsApp fails) email, else logged as Skipped. Nothing ever raises
  into the invoice/payment/issue save; sends are queued after commit.
- Every attempt is written to **Estate Notification Log** (also what stops
  duplicate reminders). It stores the template name/channel, never message text.
- Event wiring is in `hooks.py` (`Sales Invoice`, `Payment Entry`, `Issue`
  doc events; `daily` reminders; `monthly` statements).
- Because email is the fallback, **deploying this starts email notifications
  immediately** (invoice, receipt, reminder, issue update, statement) to
  residents with a real email address. Templates take over per message as
  each name is filled in.
