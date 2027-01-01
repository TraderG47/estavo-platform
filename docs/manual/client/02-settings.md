# B2 · Estate Settings

Applies to: main, 26 Dec 2026  ·  Status: DRAFT for review (batch 2, second pass)

Estate Settings is where your estate's rules are kept: open it from the desk, **Estate Settings**, and choose your estate. Everything here is yours to change **unless the last column says Flexsource**. Where a value is shown to you but set by Flexsource, it is for your information.

**Automatic messages are switched on by Flexsource at go-live**, after your data (units, residents, contact numbers) has been checked together with you. Until then no automatic message goes out on any channel. The switches for each kind of notice stay with your Estate Administrator. The one exception is the visitor check-in notice, which follows its own switch (Access codes, below). A message you send yourself to one person is not held either.

**Loosening your approval rules needs the Estate President:** raising a limit (Approvals, below) or switching off the approval of announcements is held until the President approves it, while making the rules stricter (a lower limit, approval switched on) applies at once.

Every change is kept in the form's version history: who changed what, and when.

## Services (what is switched on)

The services your estate has. A service that is not in your plan cannot be switched on here. Switching one off hides it; its records are kept.

| Setting | Default | Who may change | What it does |
|---|---|---|---|
| Access codes and gate | On | Estate Administrator | Access codes, the gate page, guard keys and sessions, visitor check-in notices, access holds and the access-code charge. |
| Infractions and fines | On | Estate Administrator | Infractions and fines. |
| Move-out workflow | On | Estate Administrator | The move-out workflow, with its exit form. |
| Levies | On | Estate Administrator | Levy runs. Off: no levy run can be started; levy invoices already raised stay. |
| Rent module | Off | Estate Administrator | The Rent module: buildings with dated owners and shares, units that can be let, and the rent agreements, schedules and statements that follow. Off: it is hidden and nothing is raised for it; everything already recorded is kept. Only shown where your subscription includes it. |
| ISP integration (NETAVO) | Off | Estate Administrator | Internet services (NETAVO). Link each unit to its resident's internet service, see whether it is on, and place or release your own holds with a reason. Flexsource assigns and connects it first; until then it shows as not connected. |

## Rent agreements

| Setting | Default | Who may change | What it does |
|---|---|---|---|
| Offer monthly rent | Off | Estate Administrator | Whether a rent agreement may be paid monthly. Off by default. |
| Offer quarterly rent | On | Estate Administrator | Whether a rent agreement may be paid quarterly. On by default. |
| Offer half-yearly rent | On | Estate Administrator | Whether a rent agreement may be paid half-yearly. On by default. |
| Offer yearly rent | On | Estate Administrator | Whether a rent agreement may be paid yearly. On by default. |
| A lease needs a signed agreement before it can start | On | Estate Administrator | A rent agreement cannot start until the signed agreement has been uploaded to it. Switch this off only if the estate keeps signed agreements elsewhere. |

## Renter registration

| Setting | Default | Who may change | What it does |
|---|---|---|---|
| A renter must give a guarantor | On | Estate Administrator | Whether a person applying to rent must name a guarantor. On by default. |
| The primary owner must agree to each applicant | On | Estate Administrator | After the office has reviewed an applicant, the primary owner approves or rejects them before a lease can start. On by default. |
| NIN verification provider | Test | Estate Administrator | The service that checks an applicant's NIN. ESTAVO sets this; leave it as it is. |
| Privacy notice version | 1 | Estate Administrator | The version of the estate's privacy notice, recorded with each consent an applicant gives. Change it when the notice changes. |

## Rent late fees

| Setting | Default | Who may change | What it does |
|---|---|---|---|
| Charge a late fee on overdue rent | Off | Estate Administrator | Off by default. On, rent that is still unpaid after its due date plus the lease's grace days gets a late fee, raised as its own invoice to the renter (never added to the rent). The fee goes to the building's payee with the rent. A late fee is never charged on a late fee. |
| Late fee is | Flat amount | Estate Administrator | Whether the late fee is a fixed amount or a percentage of the rent still owing on that period. |
| Flat late fee | - | Estate Administrator | The fixed late fee, in naira. |
| Late fee, percent of the overdue rent | - | Estate Administrator | The late fee as a percentage of the rent still owing on that period when the fee is raised. |
| Repeat the late fee each month the rent stays unpaid | Off | Estate Administrator | Off, one late fee per unpaid rent period. On, a further late fee each month the rent stays unpaid, up to the limit below. |
| Most late fees for one period | 3 | Estate Administrator | The most late fees one unpaid rent period can collect when repeating. A waived fee still counts, so it is never raised again. |

## Rent reviews

| Setting | Default | Who may change | What it does |
|---|---|---|---|
| Notice before a rent change: monthly rent (months) | 1 | Estate Administrator | How many months before a new rent takes effect the renter must be given notice, for monthly rent. The new rent starts on the first day of a rent period. |
| Notice before a rent change: quarterly, half-yearly and yearly rent (months) | 3 | Estate Administrator | The same, for quarterly, half-yearly and yearly rent. |
| Silence after a delivered notice counts as acceptance | On | Estate Administrator | On by default. A rent change the renter has not answered still takes effect if the renter opened the notice, or if you recorded that it was served by hand or by post (with a scan of the copy). A notice nobody can show was delivered never takes effect on silence. Off: the new rent needs the renter's own Accept, or you recording their written acceptance. |
| Alert the office when a notice is still unopened after (days) | 3 | Estate Administrator | How many days after a notice is served, still unopened, the office and the building's owner are e-mailed and the renter is sent a fresh link. |
| Wording of the rent review notice | - | Estate Administrator | The words of the rent review notice that the renter receives as a PDF and an e-mail. Leave it blank for the standard wording. The words in curly brackets are filled in for each renter. Have a lawyer review the wording. |

## Quit notices

Defaults follow the Lagos Tenancy Law 2011, which doesn't apply in Apapa, Ikeja GRA, Ikoyi or Victoria Island or outside Lagos. Your lawyer confirms the periods for your properties. A lease can carry its own period from its agreement, and that always wins over these.

| Setting | Default | Who may change | What it does |
|---|---|---|---|
| Quit notice: monthly tenancy (months) | 1 | Estate Administrator | How many months' notice a monthly tenancy is given before the renter must leave, where the lease's agreement sets none. The system suggests the earliest valid date and warns, but does not stop you, if you pick an earlier one. |
| Quit notice: quarterly tenancy (months) | 3 | Estate Administrator | The same for a quarterly tenancy. |
| Quit notice: half-yearly tenancy (months) | 3 | Estate Administrator | The same for a half-yearly tenancy. |
| Quit notice: yearly tenancy (months) | 6 | Estate Administrator | The same for a yearly tenancy. |
| Wording of the Notice to Quit | - | Estate Administrator | The words of the Notice to Quit that the renter receives as a PDF and an e-mail. Leave it blank for the standard wording. The words in curly brackets are filled in for each notice. Have a lawyer review the wording. |

## Rent and lease reminders

| Setting | Default | Who may change | What it does |
|---|---|---|---|
| Send rent and lease reminders | On | Estate Administrator | On by default. E-mail reminders go to the renter, with a copy worded for the building's primary owner, before rent is due, when it is overdue and before a lease ends. Switching it off stops them; the invoice e-mail and every notice you serve still go. |
| Before rent is due: monthly rent (days) | 3,1 | Estate Administrator | How many days before a monthly rent falls due a reminder is sent, as numbers separated by commas. One more goes on the due date. |
| Before rent is due: quarterly, half-yearly and yearly rent (days) | 14,7,1 | Estate Administrator | The same for quarterly, half-yearly and yearly rent. |
| Overdue reminders: repeat every (days) | 7 | Estate Administrator | Once the lease's grace days have passed and the rent is still unpaid, a reminder goes, then another this many days later. |
| Overdue reminders: at most | 4 | Estate Administrator | The most overdue reminders sent for one unpaid rent. |
| Before a lease ends: monthly rent (days) | 14,7 | Estate Administrator | How many days before a monthly lease ends the renter and the primary owner are told, as numbers separated by commas. |
| Before a lease ends: quarterly, half-yearly and yearly rent (days) | 90,60,30 | Estate Administrator | The same for quarterly, half-yearly and yearly leases. An Estate Administrator also gets a task to decide on renewal. |

## Access codes

| Setting | Default | Who may change | What it does |
|---|---|---|---|
| Max Code Requesters Per Unit | 3 | Estate Administrator | How many people from one unit may request visitor codes. |
| Standard Code Validity Options | 15 min; 20 min; 1 hr; 6 hr; 1 day | Estate Administrator | The choices of validity offered for a Standard code, one per line (for example 15 min, 1 hr, 1 day). |
| Standard Code Default Validity | 1 hr | Estate Administrator | The validity a Standard code gets when the requester does not choose; use one of the choices above. |
| Special Code Max Validity (Days) | 10 | Estate Administrator | The longest a Special (reusable) code may stay valid. |
| Special Code Max Uses | 12 | Estate Administrator | The most times one Special code can be used. |
| QR codes on access codes | Off | Estate Administrator | On, each code is sent as one picture (a QR and the code), the portal shows the QR, and the gate page offers Scan. Off, codes are text only. |
| Notify the code issuer on check-in | On | Estate Administrator | On, the resident who issued a code is told on WhatsApp when the guard lets the visitor in (the gate, the time and the guard). It follows this switch only, not the automatic-notifications switch below, and it needs WhatsApp to be set up for your estate. |

## Gate and guards

| Setting | Default | Who may change | What it does |
|---|---|---|---|
| Default gate | - | Estate Administrator | The gate recorded when a guard's check-in does not name a valid gate and the guard has no gate of their own. It must be an active gate of your estate. |
| Guard login with one-time keys | Off | Estate Administrator | On, guards sign in on the gate page with a one-time key sent to their WhatsApp instead of a password. Register every guard first. |
| Key login switched on | - | Filled in by the system | Filled in by the system when guard key sign-in was switched on. |
| Disable a guard after days without a login | 30 | Estate Administrator | A guard who has not signed in for this many days is switched off automatically. |
| Remove a disabled guard after days | 90 | Estate Administrator | A switched-off guard is removed after this many more days. |
| "Cleared exits" search on /gate | On | Estate Administrator | On, guards can look up an exit form on the gate page ("Cleared exits"). |
| Access hold on a unit | On | Estate Administrator | On, a unit's access can be put on hold, which cancels its visitor codes until the hold is lifted. |
| Do not bill the access-code charge while on hold | On | Estate Administrator | On, the access-code charge is not billed while a unit's access is on hold. |

## Billing and reminders

| Setting | Default | Who may change | What it does |
|---|---|---|---|
| Monthly billing and suspension enabled | Off | Flexsource (you can see it) | The main switch for monthly billing: while it is off, no monthly invoices are raised, no unit is suspended and no LAWMA process runs. Flexsource switches it on at go-live, once your charges and units have been checked with you. |
| Access-code charge is | Estate income | Flexsource (you can see it) | Where the access-code charge is booked. "Estate income" puts it in your estate's income. "Payable to Flexsource" keeps it as an amount you owe Flexsource, never as your income. |
| Access-code fees payable account | - | Filled in by the system | Filled in by the system when "Payable to Flexsource" is chosen. |
| Default monthly charges | - | Estate Administrator | The monthly charges, one row for each fee and unit type. A unit's own charge settings override these for that unit only. Changes to this table wait for the Estate President's approval. |
| Pre-due reminders: last N days of the month | 7 | Estate Administrator | Reminders go out on each of the last days of the month before bills fall due; this is how many days. |
| Overdue reminders: days of the month | 1,15 | Estate Administrator | The days of the month on which overdue reminders go out, separated by commas. One also goes out on the first day of the last week of the month. |

## Suspension and reactivation

| Setting | Default | Who may change | What it does |
|---|---|---|---|
| Late after (months owed) | 3 | Estate Administrator | A unit that owes this many calendar months of bills is suspended (LAWMA is not counted). A suspended unit's visitor codes are cancelled. |
| Reactivation: minimum % of balance to pay | 50 | Estate Administrator | The share of the outstanding balance a suspended unit must pay to get its services back (LAWMA is not counted). No late fee is charged. |
| Tell the Building owner when a unit's account is suspended | On | Estate Administrator | On, the building owner is told when a unit's account is suspended. |

## LAWMA

| Setting | Default | Who may change | What it does |
|---|---|---|---|
| LAWMA enabled | Off for a newly provisioned estate (estates set up before 26 Dec keep their setting) | Flexsource (not shown to you) | On, LAWMA invoices, reminders, defaulter lists and e-mails run, and residents can pay LAWMA only. Off, none of that happens and the monthly total leaves LAWMA out. Switching it on again restores everything from the next monthly run; nothing is billed back. Flexsource switches it on for your estate. |
| LAWMA reminders: first N days of the month | 7 | Estate Administrator | LAWMA reminders go out on each of the first days of the month; this is how many days. |

## Announcements

| Setting | Default | Who may change | What it does |
|---|---|---|---|
| Announcements by the Estate Office need approval | On | Estate Administrator | On, an announcement written by the Estate Office waits for the Estate President's approval before it goes out. |
| Days a notice stays on the board | 90 | Estate Administrator | How long a notice stays on the message board before it comes down. |
| Most attachments per announcement | 5 | Estate Administrator | The most files that can be attached to one announcement. |
| Longest reminder delay (days) | 14 | Estate Administrator | The longest delay you may set for a reminder to people who have not yet opened a notice. |
| Pointer messages per minute | 60 | Estate Administrator | How many short "you have a notice" messages are sent each minute when an announcement goes out, which keeps sending steady. |

## Branding

| Setting | Default | Who may change | What it does |
|---|---|---|---|
| Brand Color | - | Estate Administrator | The accent colour of your portal and documents. |
| Estate name (as people see it) | - | Estate Administrator | The name people see on the portal, in messages, e-mails and documents. Blank: your estate's registered name. |
| Portal title | - | Estate Administrator | The title shown in the browser tab of the residents' portal. Blank: the estate name. |
| Sign-in page text | - | Estate Administrator | Text shown above the sign-in form. Blank: "Sign in to" followed by the estate name. |
| Logo | - | Estate Administrator | Your logo, shown on the portal and on documents. |
| Favicon | - | Estate Administrator | The small icon shown in the browser tab. |
| Page description | - | Estate Administrator | The short description search engines and link previews show for your portal. |

## Contact

| Setting | Default | Who may change | What it does |
|---|---|---|---|
| Estate office email | - | Estate Administrator | The address people are told to write to. Replies to e-mails sent to residents come here. |
| Email sender name | - | Estate Administrator | The name your e-mails come from. Blank: the estate name. |
| Email footer | - | Estate Administrator | The last line of every e-mail. Blank: the estate name. |
| WhatsApp number shown to people | - | Estate Administrator | The WhatsApp number as people should dial it (for example +234 707 000 0000). The number itself is arranged by Flexsource. |
| Resident Placeholder Email Domain | - | Flexsource (you can see it) | For a resident who gives no e-mail address, ESTAVO makes a placeholder sign-in address from their customer number and this domain, so they can still have an account. Nothing is ever sent to it. |

## Resident lifecycle

Move-in, move-out and the people around a unit. A reason is required whenever anything in this group is changed; it is kept with the change.

| Setting | Default | Who may change | What it does |
|---|---|---|---|
| Reason for change | - | Estate Administrator | Required when anything in this group is changed. It is cleared after saving and kept in the change history. |
| WhatsApp verification prompt expires after (hours) | 24 | Estate Administrator | A "Are you ...?" WhatsApp question that nobody answers lapses after this many hours; the next message from that number asks it again, up to 3 times, and then the estate office is told. |
| Two-step move-out (Initiate, then Complete) | On | Estate Administrator | On, a move-out is started first (Initiate) and finished later (Complete). |
| Landlord clearance | Off | Estate Administrator | On, a tenant's move-out waits for the landlord to clear it in the portal (owner-occupied units, short-lets and exempt blocks are not held). Needs two-step move-out and the landlord portal. Switching it off clears every request that is waiting. |
| Landlord reminders (most) | 5 | Estate Administrator | The most reminders sent to a landlord who has not yet cleared a move-out. |
| Estate President may override clearance | Off | Estate Administrator | On, the Estate President can clear a waiting move-out without the landlord, with a written reason that is kept. Needs landlord clearance. |
| Transfer a tenant's debt to the landlord | Off | Estate Administrator | On, when a tenant moves out owing money the debt moves to the unit's owner in one entry. Off, the debt stays with the former tenant. |
| Refund a former resident's credit | Off | Estate Administrator | On, credit left at move-out becomes a refund due, paid by the Finance Office within the working days below. Off, no money moves. |
| Working days to pay a refund | 10 | Estate Administrator | The number of working days within which a refund must be paid. |
| Exit form on every move-out | On | Estate Administrator | On, every move-out has an exit form. |
| Email the exit form to staff | On | Estate Administrator | On, the exit form is e-mailed to staff. Off, only the Estate Administrator and the Estate President get it. |
| Roles emailed the exit form | - | Estate Administrator | Which roles receive the exit form by e-mail. |
| Short-let units | Off | Estate Administrator | On, the Estate Administrator or the Estate Office can declare a unit a short-let: guests are not onboarded or moved out, and no clearance or exit form applies. It cannot be switched off while a unit is a short-let. |
| Arrival grace (arrival month not billed) | On | Estate Administrator | On, the month a resident arrives is not billed. |
| Landlord portal | Off | Estate Administrator | On, owners can text LOGIN and see their units, bills and payments under My properties, even if they do not live there. Landlord clearance and change of ownership need it. |
| Change of ownership by the owner | Off | Estate Administrator | On, after the Estate Administrator allows it on a unit, the owner can submit a change of ownership, which is approved on or after its effective date. Needs the landlord portal. |
| Days a change-of-ownership permission stays open | 90 | Estate Administrator | How many days a change-of-ownership permission stays open once the Estate Administrator allows it. |

## Approvals

What waits for the Estate President (B1). A value of 0 means every one of that kind waits.

| Setting | Default | Who may change | What it does |
|---|---|---|---|
| Waivers and discounts above | 0 | Estate Administrator | Waivers, discounts and credit notes above this amount wait for the Estate President. |
| Write-offs above | 0 | Estate Administrator | Write-offs above this amount wait for the Estate President. |
| Refunds above | 0 | Estate Administrator | Refunds above this amount wait for the Estate President. Changes to levies and charges always wait. |

## Retention

How long records are kept before they are archived or removed. Financial records are never removed.

| Setting | Default | Who may change | What it does |
|---|---|---|---|
| Keep gate keys and sessions (days) | 365 | Estate Administrator | How long gate keys and gate sessions are kept. At least 365. |
| Keep used, expired and cancelled access codes (days) | 365 | Estate Administrator | How long used, expired and cancelled access codes are kept. At least 90. Older codes are archived in encrypted form, then removed, a small batch each night. |
| Keep the gate action log (years) | 3 | Estate Administrator | How long the log of what guards did at the gate is kept. At least 1. |
| Keep Former Resident records for (years) | 10 | Estate Administrator | How long records of former residents are kept. |
| Days before a sent announcement is archived | 730 | Estate Administrator | How long after sending an announcement is archived. |

## Payments (set by Flexsource)

How online payments and the automatic messages are set up for your estate. Flexsource looks after these. Where you can see a value, it is shown for your information.

| Setting | Default | Who may change | What it does |
|---|---|---|---|
| Active payment gateway account | - | Flexsource (not shown to you) | The payment account new online payments go through. |
| Payment mode | Off | Flexsource (not shown to you) | Off, there is no Pay button anywhere. Demo, only named testers see Pay. Live, every resident sees Pay. |
| Demo testers | - | Flexsource (not shown to you) | The people who see the Pay button while payments are in Demo mode. |
| Payments email (fallback) | - | Flexsource (not shown to you) | The address used for a payment when the payer has no real e-mail address. |
| Minimum for 'Pay another amount' | 1000 | Flexsource (not shown to you) | The smallest amount a payer may choose under "Pay another amount" (naira). |
| Pay ahead: most months (1 to 12) | 12 | Flexsource (not shown to you) | The most months of charges a payer can hold in credit when paying ahead, from 1 to 12. |
| Transfer window (minutes, 15 to 480) | 40 | Flexsource (not shown to you) | How long a bank-transfer payment stays open, in minutes, from 15 to 480. |
| Processing fee (% the payer adds on top) | 1 | Flexsource (not shown to you) | The processing fee the payer adds on top of a payment, as a percentage, so that your estate receives the full amount. 0 turns it off. |
| Processing fee cap (before VAT) | 1000 | Flexsource (not shown to you) | The most the base processing fee can be, in naira, before VAT. |
| VAT on the processing fee | On | Flexsource (not shown to you) | Whether VAT is charged on the processing fee. |
| VAT % on the fee | 7.5 | Flexsource (not shown to you) | The VAT rate on the processing fee, as a percentage. |
| Rejected payment notices that raise an alert (per hour) | 10 | Flexsource (not shown to you) | How many rejected payment notices in an hour make Flexsource raise an alert. |
| Failed link attempts that raise an alert (per hour) | 10 | Flexsource (not shown to you) | How many failed sign-in or pay-link attempts from one address or user in an hour make Flexsource raise an alert. |
| Missed-payment checks on | On | Flexsource (you can see it) | The main switch for the missed-payment checks. Off, a payment whose notice was missed is not recorded automatically. |
| Check every (minutes) | 10 | Flexsource (you can see it) | How often the missed-payment check runs, in minutes, from 5 to 1440. |
| Also check straight after a restart or deploy | On | Flexsource (you can see it) | Also run the missed-payment check straight after a restart or an update. |
| Also check just before the 1st-of-month suspension run | On | Flexsource (you can see it) | Also run the missed-payment check just before the monthly suspension run on the 1st. |
| Last check | - | Filled in by the system | When the last missed-payment check ran. Filled in by the system. |
| Last result | - | Filled in by the system | What the last missed-payment check found. Filled in by the system. |
| Automatic notifications enabled | Off | Flexsource (you can see it) | The go-live gate for automatic messages. While it is off, no automatic message goes out on any channel (a message you send yourself to one person is not affected, and check-in notices follow their own switch). Flexsource switches it on once your data has been checked with you. Each kind of notice also has its own switch, which your Estate Administrator controls. |
| WhatsApp Sender Number | - | Flexsource (you can see it) | The number Flexsource has registered to send your WhatsApp messages. |
| WhatsApp Phone Number ID | - | Flexsource (you can see it) | The identifier of that number with WhatsApp. |
| Landlord escalation (template name) | - | Flexsource (you can see it) | The approved WhatsApp message used to tell a landlord that a unit is suspended (see the list of messages at the end). |
| Template set | - | Filled in by the system | Which starter set of WhatsApp messages your estate was set up with. Filled in when your estate was set up. |

## Appendix: the WhatsApp messages and their template names

WhatsApp messages are sent only as approved templates. The template name in each field below is set by Flexsource and is not yours to change; a message whose name is empty is not sent. The variables are the blanks filled in for each message.

| Message | Setting | Template name | Variables | Text |
|---|---|---|---|---|
| invoice issued | Invoice issued (template name) | `estavo_invoice_issued` | 3 | Hello, a new invoice {{1}} for {{2}} has been issued on your estate account. Payment is due on {{3}}. You can view and pay it using the button below. |
| payment receipt | Payment receipt (template name) | `estavo_payment_receipt` | 3 | We have recorded your payment of {{1}} on {{2}}, reference {{3}}. Thank you. You can view your receipt using the button below. |
| payment reminder | Payment reminder / overdue (template name) | `estavo_payment_reminder` | 3 | Reminder: invoice {{1}} for {{2}} has a due date of {{3}} and is not yet fully paid. Please make payment using the link below. |
| verification prompt | Verification prompt (template name) | `estavo_number_confirmation` | 2 | Account update: this WhatsApp number has been added to the resident record of {{1}}, {{2}}. Reply YES to confirm it is your number, or NO if it is not. This number will not receive estate notices or access codes until it is confirmed. |
| household invite | Household ADD invitation (template name) | `estavo_household_invite` | 2 | Hello, {{1}} has added you to the household of {{2}} on the estate's WhatsApp line. To confirm this is your number, tap Confirm or reply HI. If this is a mistake, you can ignore it. |
| landlord escalation | Landlord escalation (template name) | `estavo_landlord_overdue` | 1 | Estate notice: the account for {{1}} in your property is overdue. Please contact the estate office for details. |
| issue update | Issue update (template name) | `estavo_issue_update` | 2 | Your report {{1}} is now {{2}}. If anything is still wrong, reply to this message or contact the estate office. |
| monthly statement | Monthly statement available (template name) | `estavo_monthly_statement` | 1 | Your estate statement for {{1}} is now available. Use the button below to view it. |
| levy notice | Levy notice (template name) | `estavo_levy_notice` | 3 | A new levy has been approved for your estate: {{1}}, at {{2}} per unit. It will be invoiced on {{3}}. For questions, please contact the estate office. |
| pre due reminder | Pre-due reminder (template name) | `estavo_pre_due_reminder` | 3 | Reminder: your charges of {{1}} for {{2}} fall due on {{3}}. Please pay before the due date using the button below. |
| overdue notice | Overdue notice (template name) | `estavo_overdue_notice` | 4 | Estate notice: the account for {{1}} has unpaid estate charges (excluding LAWMA): {{2}}. The total owed is {{3}}. If this is not paid by {{4}}, estate services for your household will be withdrawn, including all access codes. Please pay using the button below. |
| account suspended | Account suspended (template name) | `estavo_account_suspended` | 2 | Estate notice: estate services for {{1}} have been withdrawn because the account has overdue estate charges (excluding LAWMA). All access codes for your household are cancelled and new ones cannot be created. Paying at least {{2}} restores your services. Please pay using the button below. |
| services restored | Services restored (template name) | `estavo_services_restored` | 2 | Estate update: estate services for {{1}} have been restored following your payment. The balance still owed is {{2}}. Access codes cancelled earlier are not restored, but you can create new ones. |
| lawma reminder | LAWMA reminder (template name) | `estavo_lawma_reminder` | 2 | Reminder: your LAWMA fee for {{1}} ({{2}}) is unpaid. Please pay now, or LAWMA will not collect your waste this month. Use the button below to pay. |
| credit low | Credit running out (template name) | `estavo_credit_low` | 4 | Reminder: your account credit of {{1}} will not cover your charges of {{2}} due on {{3}}. Please top up at least {{4}} using the button below. |
| role change | Role change | `estavo_role_change` | 3 | Estate update: your role for {{1}} is now {{2}}. {{3}} Reply HELP to see what you can do. |
| visitor pass used | Visitor pass used (template name) | `estavo_visitor_pass_used` | 4 | Update on the visitor pass you created for {{1}}: entry was confirmed at {{2}} on {{3}} by {{4}}. This pass has now expired. |
| visitor pass checkin | Visitor pass check-in (template name) | `estavo_visitor_pass_checkin` | 6 | Update on the visitor pass you created for {{1}}: entry for {{2}} was confirmed at {{3}} on {{4}} by {{5}}. {{6}} left on this pass. |
| access hold | Template: access hold placed | `estavo_access_hold` | 2 | Estate notice: the access-code service for {{1}} has been placed on hold at the request of {{2}}. Please contact them to restore it. |
| access hold payment | Template: access hold lifted, awaiting payment | `estavo_access_hold_payment` | 2 | Estate update: the hold on the access-code service for {{1}} has been lifted. The service will be restored once this month's access-code invoice of {{2}} is paid. Send PAY to pay now. |
| access hold lifted | Template: access-code service restored | `estavo_access_hold_lifted` | 2 | Estate account update: the access hold on {{1}} was lifted on {{2}}. The gate entry service for this unit is active again. Passes cancelled during the hold remain cancelled. |
| moveout clearance request | Move-out clearance request | `estavo_moveout_clearance_request` | 4 | Estate notice: {{1}} is due to move out of {{2}} on {{3}}. The household's outstanding balance is {{4}}. Any balance still unpaid on that date may be moved to your account as the owner. Send LOGIN to this number and confirm the move-out under My properties. |
| moveout cleared | Move-out cleared | `estavo_moveout_cleared` | 2 | Estate update: the move-out from {{1}} expected on {{2}} has been cleared. The estate office will complete it. |
| moveout override notice | Move-out override notice | `estavo_moveout_override_notice` | 3 | Estate notice: the move-out from {{1}} expected on {{2}} was cleared by the Estate President. The household's outstanding balance is {{3}}. Please contact the estate office with any question. |
| moveout debt transfer | Move-out debt transfer | `estavo_moveout_debt_transfer` | 2 | Estate notice: an unpaid balance for {{1}} of {{2}} has been moved to your account following the tenant's move-out. Send BALANCE to see your account. |
| ownership change submitted | Ownership change received | `estavo_ownership_change_submitted` | 2 | Estate update: your change of ownership request for {{1}} was received on {{2}}. The estate office will review it and tell you the outcome. |
| ownership change approved | Ownership change approved | `estavo_ownership_change_approved` | 2 | Estate update: the change of ownership for {{1}} was approved on {{2}}. The new owner is now on record for this unit. |
| new owner welcome | New owner welcome | `estavo_new_owner_welcome` | 2 | Welcome to the estate. You are now on record as an owner of {{1}} from {{2}}. Send LOGIN to this number to see your account. |
| owner changed tenant notice | Owner changed (tenant notice) | `estavo_owner_changed_tenant_notice` | 1 | Estate update: the owner of {{1}} has changed. Your household and your account with the estate stay as they are. |
| new notice | New notice (template name) | `estavo_new_notice` | 1 | Your estate has posted a new notice for you: {{1}}. Tap below to read it. |
| internet paused | Internet paused (template name) | `estavo_internet_paused` | 2 | Internet notice: the internet service for {{1}} has been paused. Reason: {{2}} If you owe a balance, use the button below to pay. |
| internet restored | Internet back (template name) | `estavo_internet_restored` | 1 | Internet update: the internet service for {{1}} is back on. Thank you. |
| current balance | Current balance (template name) | `estavo_current_balance` | 2 | Estate update: the current balance on your account for {{1}} is {{2}}. Use the button below to pay any amount owed. |
