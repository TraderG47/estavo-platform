# estate_ops

Custom Frappe app for Kingsbay Estate: WhatsApp resident commands
(Meta WhatsApp Cloud API), replacing estate-platform v1's messaging/svc-gate
services.

## Data model

- **Estate = ERPNext Company.** Separate books, bank accounts, numbering per
  estate. Per-estate tunables live on the new **Estate Settings** doctype
  (one row per Company), not as Company custom fields.
- **Customer** = the billable party (household, or landlord where the owner
  pays). Invoices/subscriptions/payments all link to Customer unchanged —
  ERPNext's own billing, receipts, statements, portal keep working.
- **Contact** = each person, WhatsApp number in the standard `mobile_no`
  field. The webhook resolves sender → Contact → the Customer billing for
  their *currently active* occupancy row (`whatsapp/contacts.py`), not a
  generic Dynamic Link lookup — see "reused phone number" note below.
- **Building**, **Unit** (new doctypes in this app): Building has
  `owner_customer` (the field is **not** named `owner` — that's Frappe's
  own reserved creator field and colliding with it breaks saves). Unit links
  to Company + Building, has `owner_customer`/`occupant` Customer links
  (owner_customer defaults from the Building when unset), plus a child
  table **Unit Occupant** (`contact`, `customer` — the explicit billing
  party for that occupancy, `role`, `is_primary`, `active_from`/`active_to`,
  `can_generate_codes`, `can_generate_special_codes` +
  `special_codes_granted_by`/`_on`, `whatsapp_verified`, `authorised_by`,
  `authorised_on`).
- Custom fields added only where nothing existing covers it: `Customer`
  (`estate_status_override` + `estate_status_reason`,
  `virtual_account_number` / `_bank` / `_name` for Squad virtual accounts,
  `moved_out`), `Subscription.unit`, `User.estate_company` /
  `is_placeholder_email`.

## Account status (shared logic — also used by access codes later)

`estate_ops.utils.account_status.get_customer_account_status(customer)`
returns a dict — `{"status": "Active"|"Grace"|"Suspended", "oldest_overdue_invoice": name|None, "days_overdue": int|None}`
— computed fresh from the ledger every call (never stored):

- `Customer.estate_status_override` (Force Active / Force Suspended) wins
  if set.
- Otherwise: no overdue invoice → Active. Oldest overdue invoice within the
  owning Company's `Estate Settings.grace_days` → Grace. Beyond it →
  Suspended. `disabled` on the Customer is never consulted for this.

## WhatsApp commands (v1)

Case-insensitive; a numeric menu reply (`1`, `2`, ...) works identically to
the typed keyword. Only registered Contacts with a linked Customer get
answers — unknown numbers get a fixed refusal and nothing else. Every
inbound message + reply is logged to **WhatsApp Message Log**.

| # | Keyword | Does |
|---|---|---|
| 0 | HELP | Lists these commands |
| 1 | BALANCE | Outstanding balance |
| 2 | STATUS | Active / Grace / Suspended |
| 3 | STATEMENT | PDF, last 3 months |
| 4 | RECEIPT | PDF of most recent payment |
| 5 | PAY | Virtual account (if set) or estate's bank account + amount due |
| 6 | REPORT \<text\> | Logs a core ERPNext **Issue** (customer/contact/subject/description/priority=Medium), emails the support team, replies with the Issue ID |

`CODE <visitor name>` is **deferred** — see "Access codes (deferred)" below.
The command registry (`estate_ops/whatsapp/commands.py`) is a plain list of
`{menu, keys, label, handler}` dicts dispatched by first-word match; adding
CODE later is one more entry, nothing above it needs to change.

## Access codes (deferred — design recorded now)

The `Access Code` doctype and the `CODE`/`ADD`/`REMOVE` commands aren't
built yet, but the supporting rules are already in the `Unit`/`Unit
Occupant` model above so they don't need reshaping later:

- Up to `Estate Settings.max_code_requesters_per_unit` (default 3) occupants
  per Unit may have `can_generate_codes = 1`. Enforced today —
  `Unit.validate()` throws on save if a 4th requester would be authorised.
  Granting `can_generate_special_codes` is further restricted to an Estate
  Manager (or Administrator); `Unit.validate()` throws
  `frappe.PermissionError` otherwise and stamps
  `special_codes_granted_by`/`_on` when a grant is accepted.
- A requester needs `can_generate_codes = 1` **and** `whatsapp_verified = 1`
  to actually request a code (once that command exists). Verification: the
  person messages the estate number and confirms a one-time code, or an
  admin confirms manually.
- Who can authorise a requester: the unit's primary occupant (Owner, or main
  Tenant if the Owner doesn't live there) or an estate admin.
- Revoking (removed, or `active_to` reached) takes effect immediately,
  including cancelling that person's pending unused codes.
- Good standing is household-level: if `get_customer_account_status()` for
  the unit's billing Customer is Suspended, none of that unit's requesters
  can generate codes.
- Each Access Code records which occupant requested it — traceable to a
  person, not just a house.
- `ADD <phone> <name>` / `REMOVE <phone>` over WhatsApp (primary occupant
  authorising someone directly) is later still — v1 of CODE is request-only.
- Unregistered or unauthorised numbers get a polite refusal naming who can
  authorise them, and nothing else.

## Roles, resident portal & login

See **docs/roles.md** (roles/permissions/2FA/per-estate scoping),
**docs/bulk-onboarding.md** (CSV import + the single-resident Onboard
Resident action), and **docs/squad-integration-plan.md** (planned, not
built).

- A Website User is auto-created for a resident once their Unit Occupant
  row's `whatsapp_verified` is set — real email if they have one, else a
  placeholder `<customer-id>@<Company.resident_email_domain>` flagged
  `is_placeholder_email`.
- `LOGIN` (WhatsApp) sends a one-time sign-in link reusing Frappe's own
  "Login With Email Link" mechanism (`whatsapp/auth_links.py`) — signed,
  single-use, expires per `System Settings.login_with_email_link_expiry`.
  `RESET` reuses core `User._reset_password()` the same way, for residents
  whose placeholder email can't receive a real reset email. Both are
  rate-limited independently (`whatsapp/ratelimit.py`), since calling the
  core mechanism directly bypasses its own endpoint-level rate limit.
- `BALANCE`/`PAY` replies include a "Pay now" deep link (login link that
  redirects to `/my-estate/pay`) when the resident has portal access.
- **My Estate** portal (`www/my-estate/`) — mobile-first, PWA manifest +
  minimal service worker (installable, though real icon PNGs still need
  to be added at `public/estate_ops/icon-192.png` / `icon-512.png` — the
  manifest references them but they don't exist as files yet).
- No self-registration: `after_install` sets `Website Settings.disable_signup`,
  plus `enable_two_factor_auth`, `enable_password_policy`, `session_expiry`
  ("72:00"), and `login_with_email_link` (10 min expiry).
- Move-out is an **Archive**, never a delete — see docs/roles.md and the
  "Archive / Move Out" button on Unit. WhatsApp number lookup
  (`whatsapp/contacts.py`) only matches a Contact with a currently-active
  Unit Occupant row (`active_customer_for_contact`/`resolve_sender`), so a
  reused phone number can never surface a previous occupant's data — this
  is covered by `whatsapp/test_contacts.py::TestActiveOccupancyResolution`.
  A moved-out Customer with an outstanding balance is retroactively
  disabled once that balance clears (`portal/archive.py`'s
  `Payment Entry.on_submit` hook).

## Phase 1 status (data model, status function, roles, onboarding, move-out)

Complete. `bench --site <site> run-tests --app estate_ops` passes (3 unit +
11 integration tests — unit tests use `UnitTestCase`, not
`IntegrationTestCase`, where the doctype-named test file would otherwise
trigger Frappe's automatic global-test-record generation and crash on the
unrelated, uninstalled "payments" app's `Payment Gateway` doctype).
`scripts/e2e_check.sh <site>` additionally exercises the WhatsApp webhook's
GET verification handshake and POST signature rejection against a live
bench. Both were run against a dedicated throwaway site (`test-estate.local`)
to avoid colliding with production seed data.

WhatsApp webhook + commands + portal login (originally scoped as Phase 2 in
earlier notes) are already built and covered by the same test run, since
the data model and the webhook were developed together.

## Site config required (`bench set-config`, not committed anywhere)

| Key | Purpose |
|---|---|
| `whatsapp_verify_token` | Shared secret for Meta's GET webhook handshake — you choose this value and enter the same one in the Meta dashboard. |
| `whatsapp_access_token` | Meta Cloud API access token (from your Meta Business/App). |
| `whatsapp_phone_number_id` | The WhatsApp phone number ID from Meta. |
| `whatsapp_app_secret` | Meta App Secret — used to validate `X-Hub-Signature-256` on incoming webhooks. |
| `estate_ops_support_email` | Where REPORT notifications get emailed. Optional — skipped silently if unset. |

Webhook URL to register with Meta: `https://<site>/api/method/estate_ops.whatsapp.webhook.meta_webhook`.
