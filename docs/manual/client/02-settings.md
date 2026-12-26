# B2 · Estate Settings

Applies to: main @ 1249f42, 26 Dec 2026  ·  Status: DRAFT for review (batch 2)

Every field of Estate Settings, from the DocType. **Who may change:** *Estate Administrator* (the President and Finance Office can read); *Set by Flexsource* = only Flexsource can change it (you can still see level-2 values; the Payments block is hidden from you). **Logged:** Estate Settings keeps a version history of every change; the Resident lifecycle section also asks for a written reason, and switching automatic notifications on or off is also written to Flexsource's action log.

**Automatic notifications are set by Flexsource at go-live**, after your data (units, residents, contact numbers) has been checked together with you. Until then no automatic message goes out on any channel. The notice-type switches (for example the check-in notice) stay yours.

_Effect text is given for the fields that matter to your staff. Fields whose name is a WhatsApp template carry the one line "WhatsApp template name, set by Flexsource"; the template names are never yours to change._

## Access Codes

| Field (name) | Label | Type | Default | Who may change | What it does |
|---|---|---|---|---|---|
| `max_code_requesters_per_unit` | Max Code Requesters Per Unit | Int | 3 | Estate Administrator | How many people from one unit may request access codes. |
| `standard_code_validity_options` | Standard Code Validity Options | Small Text | 15 min; 20 min; 1 hr; 6 hr; 1 day | Estate Administrator | One per line. Shown as the choices for a Standard access code's validity. |
| `standard_code_default_validity` | Standard Code Default Validity | Data | 1 hr | Estate Administrator | The validity chosen by default for a Standard code; use one of the options above. |
| `special_code_max_validity_days` | Special Code Max Validity (Days) | Int | 10 | Estate Administrator | The longest a Special code may stay valid. |
| `special_code_max_uses` | Special Code Max Uses | Int | 12 | Estate Administrator | The most times one Special code can be used. |

## Announcements

| Field (name) | Label | Type | Default | Who may change | What it does |
|---|---|---|---|---|---|
| `announcement_requires_approval` | Announcements by the Estate Office need approval | Check | 1 | Estate Administrator | On: an announcement written by the Estate Office waits for the Estate President's approval before it goes out. |
| `announcement_default_visible_days` | Days a notice stays on the board | Int | 90 | Estate Administrator | How long a notice stays on the message board before it comes down. |
| `announcement_max_attachments` | Most attachments per announcement | Int | 5 | Estate Administrator | The most files you can attach to one announcement. |
| `announcement_reminder_max_days` | Longest reminder delay (days) | Int | 14 | Estate Administrator | The longest delay you may set for a reminder to people who have not responded. |
| `announcement_batch_per_minute` | Pointer messages per minute | Int | 60 | Estate Administrator | How many pointer messages are sent per minute when an announcement goes out (keeps sending steady). |
| `announcement_retention_days` | Days before a sent announcement is archived | Int | 730 | Estate Administrator | After this many days a sent announcement is archived. |

## WhatsApp

| Field (name) | Label | Type | Default | Who may change | What it does |
|---|---|---|---|---|---|
| `whatsapp_sender_number` | WhatsApp Sender Number | Data |  | Set by Flexsource (visible to you) | The number Flexsource has registered to send your messages. Set by Flexsource. |
| `whatsapp_phone_number_id` | WhatsApp Phone Number ID | Data |  | Set by Flexsource (visible to you) | Meta Cloud API phone number ID. Access token / app secret stay in site_config.json, never here. |
| `resident_email_domain` | Resident Placeholder Email Domain | Data |  | Estate Administrator | Used to build a placeholder login email (<customer-id>@<this domain>) for residents who don't give us a real email. |

## Services & modules

| Field (name) | Label | Type | Default | Who may change | What it does |
|---|---|---|---|---|---|
| `service_access_codes` | Access codes and gate | Check | 1 | Estate Administrator | Access codes, the gate page and guard keys, gate sessions, check-in notices, access holds and the access-code charge. |
| `service_fines` | Infractions and fines | Check | 1 | Estate Administrator | Switches Infractions and fines on or off. Switching off hides it; the records are kept. |
| `service_move_out` | Move-out workflow | Check | 1 | Estate Administrator | Switches the move-out workflow on or off. Switching off hides it; the records are kept. |

## Branding

| Field (name) | Label | Type | Default | Who may change | What it does |
|---|---|---|---|---|---|
| `brand_color` | Brand Color | Color |  | Estate Administrator | The accent colour of your portal and documents. |
| `estate_display_name` | Estate name (as people see it) | Data |  | Estate Administrator | Shown on the portal, messages, emails and documents. Blank: the Company name. |
| `portal_title` | Portal title | Data |  | Estate Administrator | The browser title of the residents' portal. Blank: the estate name. |
| `login_text` | Sign-in page text | Small Text |  | Estate Administrator | Shown above the sign-in form. Blank: "Sign in to <estate name>". |
| `estate_logo` | Logo | Attach Image |  | Estate Administrator | Uploaded on this site; shown on the portal and documents. |
| `estate_favicon` | Favicon | Attach Image |  | Estate Administrator | Uploaded on this site. |
| `meta_description` | Page description | Small Text |  | Estate Administrator | The description search engines and link previews show. |

## Contact shown to people

| Field (name) | Label | Type | Default | Who may change | What it does |
|---|---|---|---|---|---|
| `email_sender_name` | Email sender name | Data |  | Estate Administrator | The name emails come from. Blank: the estate name. |
| `email_footer` | Email footer | Small Text |  | Estate Administrator | The last line of every email. Blank: the estate name. |
| `office_email` | Estate office email | Data |  | Estate Administrator | The address people are told to write to. |
| `whatsapp_display_number` | WhatsApp number shown to people | Data |  | Estate Administrator | As people should dial it, e.g. +234 707 000 0000. The number itself is set by the Master in the registry. |

## Escalation to landlord

| Field (name) | Label | Type | Default | Who may change | What it does |
|---|---|---|---|---|---|
| `escalate_suspended_to_owner` | Tell the Building owner when a unit's account is suspended | Check | 1 | Estate Administrator | On: when a unit's account is suspended for non-payment, the building owner is told. |
| `owner_escalation_template` | Landlord escalation (template name) | Data |  | Set by Flexsource (visible to you) | Approved template with one text variable: the unit. Email is used when the owner has a real email address. |

## Former Residents

| Field (name) | Label | Type | Default | Who may change | What it does |
|---|---|---|---|---|---|
| `former_resident_retention_years` | Keep Former Resident records for (years) | Int | 10 | Estate Administrator | How many years records of former residents are kept. |

## Automatic notifications

| Field (name) | Label | Type | Default | Who may change | What it does |
|---|---|---|---|---|---|
| `notifications_enabled` | Automatic notifications enabled | Check | 0 | Set by Flexsource at go-live (visible to you) | Go-live gate, set by Flexsource once the data is verified. OFF by default. While off, NO automatic notification goes out on any channel. (Each notice type has its own swi |

## WhatsApp message templates

| Field (name) | Label | Type | Default | Who may change | What it does |
|---|---|---|---|---|---|
| `wa_template_verification_prompt` | Verification prompt (template name) | Data |  | Set by Flexsource (visible to you) | Variables: 1 name, 2 unit. |
| `wa_template_household_invite` | Household ADD invitation (template name) | Data |  | Set by Flexsource (visible to you) | Variables: 1 who added them, 2 unit. |
| `wa_template_invoice_issued` | Invoice issued (template name) | Data |  | Set by Flexsource (visible to you) | Variables: 1 invoice, 2 amount, 3 due date. Button suffix: none (static Pay now link). |
| `wa_template_payment_receipt` | Payment receipt (template name) | Data |  | Set by Flexsource (visible to you) | Variables: 1 amount, 2 date, 3 reference. URL button suffix: payment entry ID. |
| `wa_template_payment_reminder` | Payment reminder / overdue (template name) | Data |  | Set by Flexsource (visible to you) | Variables: 1 invoice, 2 amount, 3 due date. |
| `wa_template_issue_update` | Issue update (template name) | Data |  | Set by Flexsource (visible to you) | Variables: 1 issue ID, 2 status. |
| `wa_template_monthly_statement` | Monthly statement available (template name) | Data |  | Set by Flexsource (visible to you) | Variables: 1 month. |
| `wa_template_levy_notice` | Levy notice (template name) | Data |  | Set by Flexsource (visible to you) | Variables: 1 levy, 2 amount per unit, 3 invoice date. |
| `late_after_months` | Late after (months owed) | Int | 3 | Estate Administrator | A unit that owes this many calendar months of bills is SUSPENDED (LAWMA excluded). |
| `verification_expiry_hours` | WhatsApp verification prompt expires after (hours) | Int | 24 | Estate Administrator | An unanswered 'Are you ...?' prompt lapses after this long; the next message from that number sends it again, up to 3 times, then the estate office is told. |
| `reactivation_min_percent` | Reactivation: minimum % of balance to pay | Int | 50 | Estate Administrator | Share of the outstanding balance (LAWMA excluded) a suspended unit must pay to get services back. No late fee. |
| `pre_due_reminder_days` | Pre-due reminders: last N days of the month | Int | 7 | Estate Administrator | Reminders go out on each of the last N days of the month before bills fall due. |
| `overdue_reminder_days` | Overdue reminders: days of the month | Data | 1,15 | Estate Administrator | Comma-separated days; a reminder also goes out on the first day of the last week of the month. |
| `lawma_enabled` | LAWMA enabled | Check | 1 | Set by Flexsource | System Manager only. OFF: no LAWMA invoices, reminders, defaulter lists or emails, no "Pay LAWMA only" option, and the monthly total (pay ahead, covers you to, reminders) |
| `lawma_reminder_days` | LAWMA reminders: first N days of the month | Int | 7 | Estate Administrator | LAWMA reminders go out on each of the first N days of the month. |

## Billing (Phase 4)

| Field (name) | Label | Type | Default | Who may change | What it does |
|---|---|---|---|---|---|
| `billing_enabled` | Monthly billing and suspension enabled | Check | 0 | Estate Administrator | OFF until go-live (two-factor enforced and approved). While off the monthly invoice job, suspension job and LAWMA process do nothing. |

## Access-code charge accounting

| Field (name) | Label | Type | Default | Who may change | What it does |
|---|---|---|---|---|---|
| `access_code_income_treatment` | Access-code charge is | Select | Estate income | Estate Administrator | Where the Access Code Service charge is booked. Estate income: the estate's income account. Payable to Flexsource: a liability account, like LAWMA, so it is never estate  |
| `access_code_liability_account` | Access-code fees payable account | Link |  | System-maintained (read-only) | Created under Current Liabilities when 'Payable to Flexsource' is chosen. |
| `default_charges` | Default monthly charges | Table |  | Estate Administrator | One row per fee and unit type. A Unit's own Charge Settings override these for that unit only. |
| `wa_template_pre_due` | Pre-due reminder (template name) | Data |  | Set by Flexsource (visible to you) | Variables: 1 amount, 2 month, 3 due date. |
| `wa_template_overdue` | Overdue notice (template name) | Data |  | Set by Flexsource (visible to you) | Variables: 1 unit, 2 months owed, 3 total, 4 date services are withdrawn. |
| `wa_template_suspended` | Account suspended (template name) | Data |  | Set by Flexsource (visible to you) | Variables: 1 unit, 2 months owed, 3 amount to pay to restore. |
| `wa_template_new_notice` | New notice (template name) | Data |  | Set by Flexsource (visible to you) | WhatsApp template name, set by Flexsource. |
| `wa_template_restored` | Services restored (template name) | Data |  | Set by Flexsource (visible to you) | Variables: 1 unit, 2 balance still owed. |
| `wa_template_lawma` | LAWMA reminder (template name) | Data |  | Set by Flexsource (visible to you) | Variables: 1 month, 2 amount. |
| `wa_template_credit_low` | Credit running out (template name) | Data |  | Set by Flexsource (visible to you) | Variables: 1 credit, 2 monthly charges, 3 month, 4 amount still needed. |
| `wa_template_role_change` | Role change | Data |  | Set by Flexsource (visible to you) | Approved template name for role-change notices (estavo_role_change). |

## Payments

| Field (name) | Label | Type | Default | Who may change | What it does |
|---|---|---|---|---|---|
| `active_gateway_account` | Active payment gateway account | Link |  | Set by Flexsource | The gateway account new payment sessions use (Paystack through estavo-hooks). Switching between the test and live account is a settings change. |
| `payment_mode` | Payment mode | Select | Off | Set by Flexsource | Off: no Pay button anywhere (webhooks for sessions already issued are still processed). Demo: needs a sandbox account; only the Demo testers (and links belonging to them) |
| `demo_testers` | Demo testers | Table |  | Set by Flexsource | Users who see the Pay button in Demo mode. A /p/<token> link also shows Pay when its customer is linked to one of them. |
| `payments_fallback_email` | Payments email (fallback) | Data |  | Set by Flexsource | Paystack needs an email for each payment. Used when the payer has no real email (placeholder resident emails are never sent to Paystack). |
| `min_custom_payment` | Minimum for 'Pay another amount' | Currency | 1000 | Set by Flexsource | The smallest amount a payer may choose under 'Pay another amount' (naira). |
| `advance_months_cap` | Pay ahead: most months (1 to 12) | Int | 12 | Set by Flexsource | Pay ahead: the most months of charges a payer can hold in credit, from 1 to 12. |
| `transfer_session_minutes` | Transfer window (minutes, 15 to 1440) | Int | 40 | Set by Flexsource | How long a payment session stays open, in minutes (15 to 480). |
| `gateway_surcharge_percent` | Processing fee (% the payer adds on top) | Float | 1 | Set by Flexsource | The processing fee the payer adds on top, as a percentage, grossed up so the estate receives the full amount after Paystack's fee. 0 turns it off. |
| `gateway_surcharge_cap` | Processing fee cap (before VAT) | Currency | 1000 | Set by Flexsource | The most the base processing fee can be, in naira, before VAT. |
| `surcharge_vat_enabled` | VAT on the processing fee | Check | 1 | Set by Flexsource | Tick if VAT is charged on the processing fee. Untick to switch it off (e.g. on tax advice). |
| `surcharge_vat_percent` | VAT % on the fee | Float | 7.5 | Set by Flexsource | VAT rate on the processing fee, as a percentage (7.5). |
| `webhook_rejection_alert_threshold` | Webhook rejections that raise an alert (per hour) | Int | 10 | Set by Flexsource | Rejected webhooks (bad or missing signature) are recorded as Gateway Events. When more than this many arrive within an hour, the System Managers get one alert (at most on |
| `failed_link_alert_threshold` | Failed link attempts that raise an alert (per hour) | Int | 10 | Set by Flexsource | Failed password, login, pay and issue links are recorded in Activity Log. When one address or one user has more than this many within an hour, the System Managers get one |
| `default_gate` | Default gate | Link |  | Estate Administrator | Recorded when a guard's check-in names no valid gate and the guard has no default gate of their own. Must be an active Gate of this estate. |
| `notify_issuer_on_checkin` | Notify the code issuer on check-in | Check | 1 | Estate Administrator | WhatsApp the resident who issued a code when the guard confirms an entry (gate, time and guard). Not held by the notifications master switch. |
| `send_code_qr_on_whatsapp` | QR codes on access codes | Check | 0 | Estate Administrator | On: every CODE / SPECIAL reply is one picture (QR and code), the portal shows the QR, and /gate offers Scan. Off: text only. |
| `guard_key_login_enabled` | Guard login with one-time keys | Check | 0 | Estate Administrator | On: guards sign in on /gate with a key from WhatsApp (GATE), not a password. Register every guard as a Gate Guard first. |
| `guard_key_login_enabled_on` | Key login switched on | Datetime |  | System-maintained (read-only) | Recorded by the system when guard key login was switched on. |
| `guard_inactivity_disable_days` | Disable a guard after days without a login | Int | 30 | Estate Administrator | A guard who has not signed in for this many days is disabled automatically. |
| `guard_expunge_after_disabled_days` | Remove a disabled guard after days | Int | 90 | Estate Administrator | A disabled guard is removed after this many days. |
| `gate_record_retention_days` | Keep gate keys and sessions (days) | Int | 365 | Estate Administrator | At least 365. |
| `access_code_retention_days` | Keep used, expired and cancelled access codes (days) | Int | 365 | Estate Administrator | At least 90. Older codes are archived (encrypted) to off-site storage, then deleted, a small batch each night. |
| `gate_action_log_retention_years` | Keep the gate action log (years) | Int | 3 | Estate Administrator | At least 1. |
| `wa_template_visitor_pass_used` | Visitor pass used (template name) | Data |  | Set by Flexsource (visible to you) | Approved template name for the gate check-in notice of a Standard code, or the final use of a Special code (estavo_visitor_pass_used). |
| `wa_template_visitor_pass_checkin` | Visitor pass check-in (template name) | Data |  | Set by Flexsource (visible to you) | Approved template name for the gate check-in notice of a Special code with uses left (estavo_visitor_pass_checkin). |

## Missed-payment checks

| Field (name) | Label | Type | Default | Who may change | What it does |
|---|---|---|---|---|---|
| `reconcile_enabled` | Missed-payment checks on | Check | 1 | Set by Flexsource (visible to you) | Master switch. Off: nothing runs, including the startup, deploy and pre-suspension runs, and payments missed by the webhook are NOT recorded automatically. |
| `reconcile_interval_minutes` | Check every (minutes) | Int | 10 | Set by Flexsource (visible to you) | From 5 to 1440 (300 = every 5 hours). Takes effect at once, no restart. |
| `reconcile_on_startup_and_deploy` | Also check straight after a restart or deploy | Check | 1 | Set by Flexsource (visible to you) | Set by Flexsource. Also runs the missed-payment check straight after a restart or update. |
| `reconcile_before_suspension_run` | Also check just before the 1st-of-month suspension run | Check | 1 | Set by Flexsource (visible to you) | Set by Flexsource. Also runs the missed-payment check just before the 1st-of-month suspension run. |
| `last_reconcile_run` | Last check | Datetime |  | System-maintained (read-only) | Recorded by the system: when the last missed-payment check ran. |
| `last_reconcile_result` | Last result | Small Text |  | System-maintained (read-only) | Recorded by the system: what the last missed-payment check found. |

## Resident lifecycle

| Field (name) | Label | Type | Default | Who may change | What it does |
|---|---|---|---|---|---|
| `lifecycle_change_reason` | Reason for change | Small Text |  | Estate Administrator | Required when anything in this section is changed. Cleared after saving; kept in the version log. |
| `enable_two_step_moveout` | Two-step move-out (Initiate, then Complete) | Check | 1 | Estate Administrator | On: a move-out is started first (Initiate) and finished later (Complete). |
| `enable_landlord_clearance` | Landlord clearance | Check | 0 | Estate Administrator | On: a tenant's move-out waits for the landlord to clear it in the portal (owner-occupied units, short-lets and exempt blocks are not held). Needs Two-step move-out and La |
| `landlord_reminder_max` | Landlord reminders (most) | Int | 5 | Estate Administrator | The most reminders sent to a landlord who has not cleared a move-out. |
| `enable_clearance_override` | Estate President may override clearance | Check | 0 | Estate Administrator | On: the Estate President can clear a waiting move-out without the landlord, with a written reason (logged). Needs Landlord clearance. |
| `enable_tenant_debt_transfer` | Transfer a tenant's debt to the landlord | Check | 0 | Estate Administrator | On: when a tenant moves out owing money, the debt moves to the unit's owner by one Journal Entry. Off: the debt stays with the former tenant. |
| `enable_credit_refund` | Refund a former resident's credit | Check | 0 | Estate Administrator | On: credit left at move-out becomes a refund due (see Working days to pay a refund), paid by the Finance Office. Off: no money moves. |
| `refund_due_working_days` | Working days to pay a refund | Int | 10 | Estate Administrator | The number of working days within which a refund must be paid. |
| `enable_exit_form` | Exit form on every move-out | Check | 1 | Estate Administrator | On: every move-out has an exit form. |
| `exit_form_email_all_staff` | Email the exit form to staff | Check | 1 | Estate Administrator | Off: only the Estate Administrator and Estate President are emailed. |
| `exit_form_email_roles` | Roles emailed the exit form | Table MultiSelect |  | Estate Administrator | Which roles receive the exit form by e-mail. |
| `enable_gate_exit_check` | "Cleared exits" search on /gate | Check | 1 | Estate Administrator | On: guards can search "Cleared exits" on the gate page. |
| `enable_access_hold` | Access hold on a unit | Check | 1 | Estate Administrator | On: access for a unit can be put on hold. |
| `stop_access_billing_on_hold` | Do not bill the access-code charge while on hold | Check | 1 | Estate Administrator | On: the access-code charge is not billed while a unit's access is on hold. |
| `enable_short_let` | Short-let units | Check | 0 | Estate Administrator | On: the Estate Administrator can declare a unit a short-let: guests are not onboarded or moved out, and no clearance or exit form applies. Cannot be switched off while a  |
| `enable_arrival_grace` | Arrival grace (arrival month not billed) | Check | 1 | Estate Administrator | On: the month a resident arrives is not billed. |
| `enable_landlord_portal` | Landlord portal | Check | 0 | Estate Administrator | On: owners can text LOGIN and see their units, bills and payments under My properties, even if they do not live there. Needed by Landlord clearance and Change of ownershi |
| `enable_ownership_change` | Change of ownership by the owner | Check | 0 | Estate Administrator | On: after the Estate Administrator allows it on a unit, the owner can submit a change of ownership, approved on or after its effective date. Needs Landlord portal. |
| `ownership_change_window_days` | Days a change-of-ownership permission stays open | Int | 90 | Estate Administrator | How many days a change-of-ownership permission stays open once the Estate Administrator allows it. |
| `wa_template_access_hold` | Template: access hold placed | Data |  | Set by Flexsource (visible to you) | WhatsApp template name, set by Flexsource. |
| `wa_template_access_hold_payment` | Template: access hold lifted, awaiting payment | Data |  | Set by Flexsource (visible to you) | WhatsApp template name, set by Flexsource. |
| `wa_template_access_hold_lifted` | Template: access-code service restored | Data |  | Set by Flexsource (visible to you) | WhatsApp template name, set by Flexsource. |
| `wa_template_moveout_clearance_request` | Move-out clearance request | Data |  | Set by Flexsource (visible to you) | WhatsApp template name, set by Flexsource. |
| `wa_template_moveout_cleared` | Move-out cleared | Data |  | Set by Flexsource (visible to you) | WhatsApp template name, set by Flexsource. |
| `wa_template_moveout_override_notice` | Move-out override notice | Data |  | Set by Flexsource (visible to you) | WhatsApp template name, set by Flexsource. |
| `wa_template_moveout_debt_transfer` | Move-out debt transfer | Data |  | Set by Flexsource (visible to you) | WhatsApp template name, set by Flexsource. |
| `wa_template_ownership_change_submitted` | Ownership change received | Data |  | Set by Flexsource (visible to you) | WhatsApp template name, set by Flexsource. |
| `wa_template_ownership_change_approved` | Ownership change approved | Data |  | Set by Flexsource (visible to you) | WhatsApp template name, set by Flexsource. |
| `wa_template_new_owner_welcome` | New owner welcome | Data |  | Set by Flexsource (visible to you) | WhatsApp template name, set by Flexsource. |
| `wa_template_owner_changed_tenant` | Owner changed (tenant notice) | Data |  | Set by Flexsource (visible to you) | WhatsApp template name, set by Flexsource. |

## Estate President approvals

| Field (name) | Label | Type | Default | Who may change | What it does |
|---|---|---|---|---|---|
| `approval_threshold_waiver` | Waivers and discounts above | Currency | 0 | Estate Administrator | Larger waivers, discounts and credit notes wait for an Estate President. 0: every one waits. |
| `approval_threshold_write_off` | Write-offs above | Currency | 0 | Estate Administrator | 0: every write-off waits. |
| `approval_threshold_refund` | Refunds above | Currency | 0 | Estate Administrator | 0: every refund waits. Changes to levies and charges always wait. |
