# Access codes and household authorisation (Phase 3)

Implements `estate-ops-spec.md` section 4. Code: `estate_ops/access/`.

## Rules

| | Standard (default) | Special (reusable) |
|---|---|---|
| Who | any authorised requester | only occupants an **Estate Administrator** granted `can_generate_special_codes`; Estate Administrator / Estate Office staff can issue directly |
| Uses | exactly 1 | 1 to `special_code_max_uses` (12) |
| Validity | 15m / 20m / 1h / 6h / 1d, default 1h (`standard_code_validity_options`) | any, up to `special_code_max_validity_days` (10) |
| Ends | on first use or when validity ends | when all uses are spent or validity ends |

A requester needs `can_generate_codes` **and** `whatsapp_verified` **and** an
active occupancy **and** a household that is not SUSPENDED (the shared
`get_customer_account_status`). No daily cap. Codes are 6 digits, unique among
Active codes.

Bounds are enforced twice: in the WhatsApp parsing and in `AccessCode.validate`
(so desk-created codes obey them too).

## WhatsApp commands

Shown in `HELP` only to senders who are eligible for them.

| Command | Who | Example |
|---|---|---|
| `CODE <visitor> [15m\|20m\|1h\|6h\|1d]` | any authorised requester | `CODE John Smith 6h` |
| `SPECIAL <visitor> <uses> <validity>` | special-right holders | `SPECIAL Plumbers 4 3d` |
| `CODES` | any authorised requester | lists active codes, time left, uses left |
| `USERS` (or `LIST`) | any household member (menu 15) | primary: everyone; others: own entry + who the primary is |
| `ADD <phone> <name>` | primary occupant | `ADD 08031234567 Ada Okafor` |
| `REMOVE <number>` or `REMOVE <phone>` | primary occupant | `REMOVE 2` (then `YES`) |

`ADD` creates a Contact and a `Household` Unit Occupant (`can_generate_codes=1`,
`whatsapp_verified=0`, `authorised_by/on` set). The limit
(`max_code_requesters_per_unit`, default 3, **including the primary occupant**)
is enforced by `Unit.validate`; a further add replies "This household already has
3 authorised users. Remove one first." The new person is sent a best-effort
WhatsApp prompt; WhatsApp only permits free-form messages inside the 24h window,
so if it doesn't deliver, the primary occupant is told to have them send `HI`,
which starts the normal YES/NO verification. A number already registered to any
active household is refused without saying whose.

`REMOVE <n>` / `REMOVE <phone>` (Household and Staff members only; the Primary Resident can never be removed through WhatsApp) **always asks first**: "Remove <name> (<role>, <masked
phone>)? Reply YES to confirm or NO to cancel." (state in the cache, 10-minute expiry;
`NO` or a timeout cancels). After `YES` the member's occupancy is ended (`active_to` =
yesterday, so it takes effect immediately), their code rights are cleared, their unused
codes are cancelled (by `Unit.on_update`), and the reply says who was removed, how many
codes were cancelled and the new count. `<n>` is resolved against the **snapshot of
people** (occupant-row identities) saved when `USERS` was last sent: if the household
differs from that snapshot, or no list was shown, the list is shown again and nothing
happens. The primary can't be removed (not even by a stale number).

## `USERS` / `LIST`

For the **Primary Resident** only (Household and Staff members get "Only the primary
resident, <first name>, can view or manage household members."). Active members of the unit:
a header ("Household members - <unit>"), "N of L authorised to request codes" (N = active
members with `can_generate_codes`, L = `max_code_requesters_per_unit`), then per person:
name, role, primary yes/no, phone masked as `0803•••3624`, WhatsApp verified, can request
codes, special-code right, date added, and the footer "To remove someone: REMOVE <number>
(e.g. REMOVE 2). To add: ADD <phone> <name>."

## Who may do what

See roles.md ("WhatsApp menus by role"). Short version: the Primary Resident runs the
household; Household and Staff members may use CODE, CODES, CODES REPORT (their own codes),
REPORT and, with the Estate Administrator's grant, SPECIAL (if they are authorised requesters);
a non-resident landlord has **no** access-code rights and is a visitor at the gate.

## Cancellation (immediate, one place: `Unit.on_update`)

Unused codes are cancelled when a requester is removed (desk, `REMOVE`, or
Move-out), loses `can_generate_codes`, moves out, or - for **Special** codes
only - loses the special-code right.

## Gate

`/gate` (Security Gate home page): enter the 6-digit code, see valid/invalid with
the reason (used / expired / cancelled / no such code), visitor, unit, type, time
left and uses remaining. Standard: one tap confirms the single entry. Special:
enter the **headcount** arriving now; each person is one use; refused if it
exceeds the remaining uses. Every check-in is an `Access Code Use` row (time,
gate, guard, headcount, note). `check_in` takes a row lock (`for_update`) and
re-checks status/expiry/uses inside it, so simultaneous guards can't overshoot.
Invalid-code attempts are rate limited per guard (10 per 5 minutes).

Expired codes are marked by the 5-minute scheduler job `expire_codes` and also at
verification time.

## QR codes (switch `send_code_qr_on_whatsapp`, default off)

On: every `CODE` / `SPECIAL` reply is one WhatsApp picture (QR card) with the text reply as its caption, the portal shows
the card with Share image, and `/gate` has Scan. The QR holds `ESTAVO:<company abbr>:<code>`, never an address. Pictures are
made when asked for and never stored. If the upload or send fails the plain text goes instead. `access/qr.py`.

## Guard login with one-time keys (switch `guard_key_login_enabled`, default off)

`access/guard_keys.py` (keys, sessions, the number rule), `access/guard_admin.py` (office actions, daily jobs, summary,
retention), `estate_ops/gate.py` (`redeem_key`, `end_shift`). Records: Gate Guard, Gate Key (SHA-256 only), Gate Session,
Gate Guard Action Log. A guard-only login lasts exactly as long as its Gate Session (`before_request`). The session expiry in
System Settings must be at least 168 hours. Rules: browser addendum §3.

## Cleared exits

Every check is a `Gate Exit Check` row. "Record departure" stamps the Move Out Request once. The exit form's QR holds
`ESTAVO-EXIT:<ref>`; forms printed earlier hold an address, from which only the reference is read.

## Gates and the check-in notice (spec §4, decision 26)
**Gates.** `Gate` doctype: gate name, estate (Company), type **Physical / Virtual**, active. Seeded: **Main Gate** and **Back Gate** (physical). A **Virtual** gate is for traffic diverted through a neighbouring estate: the Estate Administrator creates it when needed ("Via <estate name>"), keeps it active during the diversion and switches it off afterwards; none are seeded. Only **active** gates appear in the `/gate` picker.
* `default_gate` in Estate Settings (Main Gate for Kingsbay); an optional `default_gate` on a guard's User overrides it (empty for the current guard; set it on the User form, System Manager).
* **/gate picker** preselects: the gate last used on this phone, then the guard's default, then the estate default.
* **`check_in` checks the gate on the server.** Accepted only if it is an active Gate of the guard's Company (the guard's `estate_company`, or the code's Company when the guard has none). Otherwise the guard's default, then the estate default, then blank (the notice says "at the estate gate"). A wrong or missing gate never blocks a check-in; the fallback is recorded on the use row (`gate_requested`, `gate_fallback`).

**Check-in notice to the issuer** (`access/checkin_notice.py`). After each `Access Code Use` row is committed a background job WhatsApps the code's issuer: visitor, masked code, gate, time, and the guard ("Musa A."). One notice per row (the row name is the key); a Special group entry is one notice.
* Sent only if the issuer (`requested_by`) is still an active, WhatsApp-verified occupant of that unit; otherwise logged Skipped ("issuer no longer active", "issuer not verified"). Desk-issued codes: Skipped ("desk-issued").
* Inside the 24-hour window: free text. Otherwise a template, chosen by the case: `kingsbay_visitor_pass_used` (a Standard code, or the final use of a Special code) or `kingsbay_visitor_pass_checkin` (a Special code with uses left; neither carries the access code), each only once its name is in Estate Settings (*Visitor pass used*, *Visitor pass check-in*); until then Skipped. No email fallback.
* Switch: Estate Settings > *Notify the code issuer on check-in* (default on). Not held by the notifications master switch.
* Logged in the **Estate Notification Log** (links to the Access Code and the use row). The row's *Notice* status follows Meta's delivery statuses (Sent, Delivered, Read, Failed; never backwards). A send that failed on our side is retried at 1, 5 and 15 minutes, then stays Failed. Shown as the *Notice* column in **Access Code History**.

## Access hold and move-out

* **Access hold** (`access/hold.py`): Unit > Actions > Place / Lift access hold. While held, no code can be created
  (WhatsApp, portal or desk) and the gate refuses the unit's codes. The access-code charge (Items ticked *This is an
  access-code charge*) is not billed for a month in which the unit is held on the 1st. Lifting raises the full month if it
  has no invoice; codes return when it is paid. With billing switched off, no charge for the unit, or in the arrival
  month, there is nothing to pay and the service returns at once.
* **Move-out** (`portal/moveout.py`): Initiate on the Unit, then Complete on the Move Out Request. The exit form
  (EXIT-YYYY-#####) is checked at `/gate` under "Cleared exits", valid from 3 days before to 7 days after the date.
* **Switches:** Estate Settings > Resident lifecycle, read through `utils/lifecycle.py` only.

## Time zone

Frappe stores naive datetimes in the **system** time zone, which is
`Africa/Lagos` (set by `install.set_regional_defaults` on new sites and by the
one-off patch `patches/set_lagos_time_zone.py` on existing ones; the patch also
converts the app's stored timestamps and `Scheduled Job Type.last_execution`,
otherwise the scheduler stalls for the offset). Nothing in the app uses
`datetime.now`/`utcnow`: everything goes through `frappe.utils.now_datetime()`
and friends, i.e. the system zone. The host and containers stay on UTC; the
user-crontab backup and ofelia run on UTC and are unaffected.

## Gate confirmation

`check_in` returns `entered_at`, `admitted`, `uses_remaining`; the page shows a
green "Entry recorded" panel from that response and clears the code box. It
never calls `lookup` afterwards (a test guards this), so red "already used" only
appears when a guard checks a used code.

## History: `CODES REPORT` and the Desk report

`access/history.py` builds the rows once: masked code (`79••53`), visitor, type,
created by, created at, validity chosen, valid until, final status (Used /
Expired (time ran out) / Cancelled (reason) / Still active - computed, so a code
past `valid_to` reads Expired even before the 5-minute job marks it) and all
check-ins. WhatsApp `CODES REPORT [1w-4w]` renders it to a landscape A4 PDF (one table, a row per code; layout in `history.py`: `_REPORT_HTML`, `PDF_OPTIONS`) (primary: whole
household; others: codes they created; 5 per person per day) and
`Access Code History` (Script Report, Estate Administrator / Estate Office / System
Manager) shows the same rows for any unit.

## Tests

`estate_ops/access/test_access_codes.py` (38 tests) and `test_phase3b.py` (time zone, gate panel, history PDF and Desk report): presets, single use, expiry
at verification, special bounds/headcount, eligibility (suspended, unverified,
no right), ADD/REMOVE and the limit, cancellation on remove/move-out/revoked
right, HELP eligibility, gate permissions and what the guard can see.
