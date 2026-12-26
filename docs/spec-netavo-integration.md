# ESTAVO ↔ NETAVO integration — design

**Owner:** Gabriel Adeyemo (Flexsource Solutions Limited)
**Status:** design v2, 26 Dec 2026. Aligned with the NETAVO brief as updated on 26 Dec (estate collection optional) and `netavo-open-api-v1.yaml` **v0.1.1-draft**. **Not to be built yet:** the API is a draft.
**Answers:** the NETAVO brief of 26 Dec 2026 (`handoff-estavo-multitenant-netavo-api.md`).
**Scope:** multi-tenant ESTAVO (estavo-platform) only. Kingsbay has its own design (`spec-addendum-netavo-integration.md`, for `estate_ops`). This design keeps the same concepts and contract requests so NETAVO gets one consistent ask.

**Decisions recorded (Gabriel, 26 Dec 2026):**
- The integration is an optional module: off by default, assigned by the Master, then configured.
- An ESTAVO licence lapse never cuts residents' internet.
- **Usernames are never hard-coded.** They come from the ISP's own user accounts, whatever their format (`blk3flt4@willcrown.net`, `hse17unt5@kingsbay.net`, or anything else). See section 3.
- Collecting internet fees is optional per estate and mirrors NETAVO's `collection_mode`. See section 8.

---

## 0. Summary

ESTAVO gains an optional module, **ISP integration (NETAVO)**. An estate can use it to:
- link its units to residents' internet services;
- see each service's status;
- place and release **its own holds**, by rule or by hand, always with a reason.

An estate can also, **optionally**, collect its residents' internet bills for the ISP. That follows the ISP's collection mode, and the money is split straight to the ISP's own Paystack subaccount (section 8).

ESTAVO never switches internet on, and never talks to network equipment. Everything goes through the NETAVO API. **No username or username format is built in.** Usernames come from the ISP's own accounts (section 3).

The module is:
- **assigned only by the ESTAVO Master**, at client creation or later;
- **connected by Flexsource**, who enters the credentials;
- then **configured by the estate**: mapping and rules.

It is off unless all three have happened.

**An ESTAVO licence lapse never cuts residents' internet** (section 9).

---

## 1. Lifecycle of the feature for one tenant

| State | Who moves it | What the estate sees | What ESTAVO may do |
|---|---|---|---|
| **Not assigned** (default) | — | Nothing: no menu, pages or settings | Nothing |
| **Assigned** | ESTAVO Master: tick at creation (console v2 *New client*), or later per client | "ISP integration: not connected yet (Flexsource will set this up)" | Nothing |
| **Connected (sandbox or live)** | Flexsource operator: enters the connection details, and *Test connection* passes | Service mapping, status display, manual holds (if enabled), rule set-up | Read calls. Holds once rules or manual controls are switched on |
| **Rules on** | Estate Administrator, each rule separately | Automated holds, with preview and approval | Rule-driven holds within caps |
| **Paused** | ESTAVO Master (kill switch), or automatically on licence hold (section 9) | "Automatic holds paused" banner | **No new holds. Releases still go through** |
| **Winding down** | ESTAVO Master: un-assigns, or deprovisions the tenant | Read-only list of holds being released | Release only, then disconnect |

**Assignment is an entitlement.** The key is `isp_netavo`, in the signed per-tenant entitlement list (phase 5). Until phase 5 merges, it's a Master-only flag in Estate Settings at permission level 2, the same pattern as `notifications_enabled`. The registry records it as `features: [isp_netavo]`, so provisioning can set it at creation.

---

## 2. Connection settings (per tenant)

Only a Flexsource operator can change these. The Estate Administrator sees the instance name, the environment and the last test result, never a secret.

| Field | Notes |
|---|---|
| `instance_url` | The ISP's NETAVO base URL, for example `https://billing.willcrown…/api/netavo/v1` |
| `environment` | `sandbox` or `live`, like Paystack test and live. Each needs its own credentials |
| `client_id` | Not secret |
| `client_secret` | **Secret.** Entered once through a never-print command (`ops/tenant.py netavo-connect <tenant>`), or through a console v2 form. Stored encrypted in the site; never shown, logged or exported again |
| `webhook_signing_secret` | **Secret.** Held by **estavo-hooks**, not the site, because hooks receives the webhooks (section 7) |
| `scope_label` | Read from NETAVO at test time (the estate or area the client is scoped to). Shown to staff so they can see it's the right estate |
| `connection_status` | `untested`, `ok` or `failing`, plus the time and message of the last test |

**Test connection** gets a token, calls the proposed `GET /client` (section 14), and lists the data scope, the granted scopes, the caps, the allowed reason codes and the **collection mode**. It refuses to mark the connection `ok` if any of these are true:
- the scopes don't match the mode. `none` allows `services:read services:control`, plus `webhooks:manage` if ESTAVO registers its own webhook. `estate_exclusive` and `shared` also allow `billing:read billing:write`;
- `services:force` is granted;
- the scope is empty;
- NETAVO's `collection_mode` differs from the tenant's `isp_collection_mode`;
- a collection mode is set but no ISP Paystack subaccount is recorded (section 8.1).

**Changing ISP:** one tenant has one active connection. Switching first winds down the old one (section 1), then connects the new one, and the unit links are re-validated against the new instance. History is kept.

---

## 3. Linking units to services

### Data model
**ISP Service Link** (one per unit per service):

| Field | Notes |
|---|---|
| `unit` | Link to Unit |
| `occupant` | The Customer or resident at link time. Informational |
| `service_id` | NETAVO's ID: **the key ESTAVO stores and uses** |
| `matched_by` | `pppoe_username`, `ont_serial` or `manual` |
| `identifier_value` | What staff entered or imported |
| `verified_at`, `last_status` | From the last lookup or webhook |
| `state` | `active`, `ended` |

### Usernames: never hard-coded
The PPPoE username belongs to the **ISP's user account**. Each ISP chooses its own format, and it can differ between estates, between blocks, and for exceptions such as businesses or units with two services. Examples: `blk3flt4@willcrown.net`, `hse17unt5@kingsbay.net`. So:
- **No username, format, domain or ISP name appears in ESTAVO code, fixtures or templates.**
- **NETAVO is the source of truth.** ESTAVO stores the `pppoe_username` that NETAVO *returns* for a linked service. It never stores a username it constructed but hasn't confirmed.
- **An optional pattern is a helper, never a rule.** A tenant, or a Block within it, can set a `username_pattern` built from the unit's own fields, for example `blk{block_no}flt{flat_no}@willcrown.net` or `hse{house_no}unt{unit_no}@kingsbay.net`. It's used only to *propose* candidates for the auto-map preview.
  - Placeholders: `{block_no}`, `{building_code}`, `{house_no}`, `{flat_no}`, `{unit_no}` (digits taken from the unit's own records), `{unit_label}` (spaces removed), `{unit_id}`.
  - The settings page previews three sample units.
  - **A blank pattern means no auto-mapping**, and everything is linked by hand or by import.
  - A pattern change never alters existing links.
- A candidate becomes a link only after `GET /services/lookup` finds it **and** a staff member confirms it.

### How links are made
- **Auto-map preview (optional, needs a pattern):** for each unit the pattern covers, ESTAVO looks up the candidate username. The report lists *matched*, *not found*, *customer name differs from the unit's primary resident*, and *several services*. Nothing is linked until the Estate Manager confirms, per unit or with **Confirm all matched**.
- **Single:** on the unit page, staff enter whatever identifier they have: the username as the ISP issued it, the ONT serial, or NETAVO's service ID. ESTAVO calls `GET /services/lookup` and shows the name, address and plan NETAVO returns. Staff confirm, and the link is saved with `service_id` and NETAVO's `pppoe_username`.
- **Bulk:** a CSV import (`unit, identifier_type, identifier`), for example the ISP's own export of user accounts. Each row is looked up. The result is a preview (matched, not found, out of scope, already linked elsewhere). Staff approve, and only matched rows are saved.
- **IP addresses are never used to link.** They change. They may be used for a one-off lookup ("who is on this IP right now"), shown, never stored.
- **Several services per unit** are allowed.
- **If NETAVO renames a username,** ESTAVO updates its copy from the next lookup or event. The link is keyed on `service_id`, so nothing breaks.

### Move-out and change of hands
- **Resident moves out** (estate move-out completed): the link stays on the unit. A `vacated` hold is **proposed** (section 4), not automatic, by default.
- **New resident moves in:** staff confirm whether the service is still the same. If NETAVO reports a different customer for that service (`service.customer_changed`, proposed in section 14), the link is flagged for review, and any ESTAVO hold on it is held back from rules until a person confirms.
- **Unit sold or ownership changes:** the same review flag.
- ESTAVO never moves a service between customers. That happens at the ISP.

---

## 4. Rules engine

**ISP Rule** (one row per rule; each is off by default):

| Rule | Trigger | NETAVO call | Defaults |
|---|---|---|---|
| **Dues unpaid** | An estate invoice overdue ≥ N days, and the outstanding amount ≥ ₦X | Hold `suspend`, `mode=walled_garden`, `reason_code=estate_dues_unpaid` | N = 30, X = 0, notice period 7 days, approval **on** |
| **Dues cleared** | The resident's estate balance is no longer over the threshold | Release that rule's hold | Automatic, no approval |
| **Vacated** | Move-out completed | Propose hold `suspend`, `reason_code=vacated` | **Proposal only**. `terminate` is manual only, with President approval |
| **Access hold** | ESTAVO access hold placed on the unit | Hold `suspend`, `reason_code=estate_access_hold` (new code) | Off |

### For every rule
- **On/off** and thresholds, set by the Estate Administrator.
- **A notice before the hold.** The resident is warned N days ahead, by email or WhatsApp per their settings, using the same wording as the hold notice. No warning, no hold.
- **Preview (dry run).** Each run first calls NETAVO with `dry_run=true` and produces a batch of who would be held, why, and the amounts.
- **Approval.** The batch goes to the President (or the role set) as one Approval Request. Rejecting it drops the whole batch. Approving sends it.
- **Caps.** Each rule has its own cap per run (default 20 services) and per day. ESTAVO refuses a batch above its cap before NETAVO is ever called. NETAVO's own suspension cap applies on top (HTTP 423 means the whole batch waits, and staff are alerted).
- **Quiet hours.** No rule-driven holds between 18:00 and 08:00, or on Sundays and public holidays (configurable). Releases are **never** delayed by quiet hours.
- **Exemptions.** A per-unit "never auto-hold" flag, with a reason. Examples: medical need, a dispute in progress.

**Releases always beat holds:** dues cleared, a manual release, or wind-down. They skip approval, caps and quiet hours.

---

## 5. Manual controls (unit page)

- **Status panel:** NETAVO effective status, **every suspension reason** (ISP billing, ESTAVO hold, staff, another client's hold), paid-until, online and last seen, plan. Refreshed when the page opens and on webhooks.
- **Place hold:** type (`pause` or `suspend`; `terminate` is shown only to the President), mode, reason code, reason text (required, at least 10 characters), optional end time, and an attachment (**required** for `legal` and `security`). A dry-run result is shown before confirming.
- **Release hold:** releases **ESTAVO's own** hold only, with a reason. The panel explains if the service stays off for another reason, such as an unpaid ISP invoice.
- **History:** every hold and release, with who, why, the NETAVO response and confirmation times.

---

## 6. What the resident sees

On the resident portal and in the message for each channel:
- **ESTAVO hold active:** "Your internet service has been paused by the Estate Office because of <reason in plain words>. To restore it: <action>." For dues, the action is **"Pay estate dues: ₦X"**, the same Pay button used everywhere in ESTAVO. After payment: "Payment received. Your internet will be restored shortly." The status updates when NETAVO confirms, and the message changes only after confirmation.
- **Also suspended by the ISP** (unpaid ISP invoice): "Your internet provider also needs payment. Please pay your provider directly." It gives a link to the ISP's portal, never account numbers (NETAVO rule 6).
- **It fits the "non-payers can log in only to pay" rule:** a resident on a dues hold can sign in, see the notice, and pay. Nothing else is needed.
- **The estate's contact:** the estate office phone and email from Estate Settings. The same text is sent to NETAVO as the walled-garden contact (proposal 5 in section 14).

---

## 7. Webhooks

**Route:** NETAVO → `https://hooks.flexsourceltd.com/netavo/webhook/<connection-id>`. This is the same public receiver Paystack uses. **No tenant site is exposed to NETAVO.**

**In estavo-hooks:**
1. Find the connection by `<connection-id>`. An unknown ID gets a 404.
2. Verify `X-Netavo-Signature` with HMAC-SHA256 over `t.body`, using the connection's secret. Reject if `t` is more than 5 minutes off, or the signature doesn't match. A rejection raises an alert after 5 in an hour.
3. Deduplicate on `event_id`: hooks keeps the IDs seen for 30 days.
4. Forward to the tenant site with the existing hooks-to-site credential. Retry with backoff. Undeliverable events go to `unrouted`, exactly like Paystack.

**On the site** (**ISP Event** inbox, unique on `event_id`):

| Event | What ESTAVO does |
|---|---|
| `hold.placed`, `hold.released`, `hold.completed` | Confirm the matching ISP Hold. **Only now does ESTAVO show "held" or "released".** |
| `service.suspended`, `service.restored` | Update the status panel and the resident notice |
| `service.cancelled`, `service.ended` | Mark the link `ended` |
| `service.customer_changed` (proposed) | Flag the link for review (section 3) |
| `outage.started`, `outage.resolved` | Optionally post an estate announcement, if the estate turns that on |
| `payment.received`, `invoice.paid` (collection modes) | Confirm the ISP Payment as posted, and refresh the resident's internet balance |
| `invoice.created`, `invoice.overdue` (`estate_exclusive` only) | Notify the resident, with a link to Pay internet |
| `client.updated` (proposed) | Re-run *Test connection*. If the mode or scopes now differ, alert and pause collection |

ESTAVO stores `payment.received_during_hold` and `usage.*` but doesn't act on them, and ignores unknown events.

**Reconciliation:** every night, and on demand, ESTAVO lists NETAVO's active holds for this client (proposed `GET /holds?state=active`) and compares them with its own. Any difference becomes an alert. ESTAVO never quietly "fixes" it.

---

## 8. Payments: three collection modes (optional per estate)

Each tenant has `isp_collection_mode`, which **must match** the `collection_mode` the ISP has set for that client in NETAVO. *Test connection* checks it, and a mismatch blocks saving. **In every mode, NETAVO alone enforces unpaid internet bills.** ESTAVO's holds are only ever for estate reasons.

| | `none` (**default**) | `estate_exclusive` | `shared` |
|---|---|---|---|
| Who collects | The ISP, through NETAVO's own virtual accounts | **Only the estate, through ESTAVO.** NETAVO hides its own payment routes for these residents | Both |
| ESTAVO shows | Internet status and holds only | Internet balance, invoices (PDF from NETAVO), due dates, receipts, **Pay internet** | The same as exclusive, plus a warning when NETAVO already shows the bill as paid |
| Invoice notices from ESTAVO | No | Yes (`invoice.created`, `invoice.overdue`) | No; the ISP sends its own |
| `billing:read` and `billing:write` | Not requested (NETAVO returns 403) | Yes | Yes |
| Duplicate risk | None | Low | Possible: checked live and flagged |

Changing the mode is refused while internet payments are pending or unposted.

### 8.1 Money flow: the ISP's money never sits with the estate or with Flexsource

**The rule:** internet money is the ISP's, and Paystack forbids holding third-party funds (confirmed by Paystack on 23 Dec). So **a collection mode can only be switched on if the ISP has its own verified Paystack subaccount.** Each internet payment is split **directly to the ISP's subaccount** in a per-payment split group, the multi-payee mechanism from Q22. The estate never receives it and then passes it on. Unlike Kingsbay's design, there's no "Internet Fees Payable" liability account to settle later.

- **Payment:** its own Paystack transaction with purpose `internet`, separate from estate dues. Combining them in one checkout is possible later, but kept out of v1 for clarity.
- **The licence-credit sweep never applies to internet payments.** The sweep takes up to 3% of *the estate's* online payments to top up its licence credit. Internet money isn't the estate's, so the hooks routing excludes purpose `internet` from the sweep.
- **Flexsource's fee on internet collection:** none by default. Optionally, by written agreement with the ISP, a licence term `isp_collection_fee_percent` (default 0) adds Flexsource as a second payee in the same split, so it's paid at settlement and never deducted afterwards. Which party bears it (ISP or resident surcharge) is an open point.
- **The Paystack fee** is shared in proportion between the payees, the same behaviour proved in Q38.

### 8.2 The flow (`estate_exclusive` and `shared`)
1. **Pay internet** appears only for a linked, verified service with **no active hold**, because NETAVO closes payment routes during a hold.
2. **The amount** is fetched live from NETAVO when the session opens: the proposed `GET /services/{id}/payable`, or `GET /customers/{id}/balance` until that exists. The choices are "pay outstanding" or "pay another amount" (with a minimum). The amount is fixed for that session.
3. **Shared mode** re-reads NETAVO's outstanding amount just before checkout and again when the payment confirms. If it dropped before checkout, the resident is warned. If it dropped after payment, the posting is marked `possible_duplicate`, and NETAVO keeps the money as credit.
4. **When Paystack confirms**, an **ISP Payment** record is created, and `POST /payments` is sent with `method=estate_collection`, `client_reference` set to the ISP Payment's name, the Paystack reference in `note`, and `service_id`. It goes through the outbox with the same Idempotency-Key on every retry.
5. **If NETAVO refuses:** 409 (a hold was placed mid-payment) or 403 (the mode changed in NETAVO) leaves the payment **Rejected**. The money is already in the ISP's subaccount, so it's never lost: the ISP applies it by hand or refunds it, both parties are alerted, and a 403 also flags that the two systems' modes disagree.
6. **Receipt:** ESTAVO sends "received ₦X for the internet service at {unit} on behalf of {ISP}". NETAVO records the payment against the resident's ISP account.

### 8.3 Reconciliation
Daily, for each connected tenant: **Paystack settlements to the ISP's subaccount ↔ ESTAVO's ISP Payments ↔ NETAVO's `GET /settlements`**. Any line that doesn't match on all three appears in a report for the estate's Finance Office and Flexsource. Nothing is auto-corrected.

### 8.4 VAT
- **The internet fee is the ISP's supply.** The ISP charges VAT on its own invoice (in NETAVO). ESTAVO collects the gross amount NETAVO says is payable, and adds no VAT.
- **ESTAVO and the estate act only as collection agents.** No VAT line appears on the resident's receipt beyond what NETAVO's invoice shows.
- **Flexsource's optional collection fee,** if used, is Flexsource's own supply. It appears on Flexsource's monthly Tax Invoice to the paying party under the platform VAT settings.
- Have the accountant confirm this treatment, with Q50.

### 8.5 How it sits with licence credit
There's no "Technology Service Fee" any more. It was replaced by the licence-credit model (21 Dec). Internet collection is separate from licence credit:
- internet payments are never swept;
- they never count towards the estate's billable units or charges;
- they don't affect the licence balance.

---

## 9. ESTAVO licence and the integration

**Answer to the brief: no. An ESTAVO licence expiring, being on hold or ending never places an internet hold**, and no ESTAVO billing event (licence credit running out, unpaid Flexsource invoices) ever touches residents' internet.

What happens in each case:
- **Licence on hold:** the integration goes to **Paused**. No new holds of any kind are placed, but **releases keep working**: dues cleared, manual releases, wind-down. Without this, a resident who paid their estate dues would stay offline because the *estate* hadn't paid Flexsource.
- **Licence ended, feature un-assigned, or tenant deprovisioned:** **wind-down.** Every active ESTAVO hold is released (shown first as a dry-run list), confirmed through the webhooks, then the connection is removed. Deprovisioning is blocked until no active ESTAVO holds remain.
- **Kill switch (Master):** stops new holds instantly for one tenant, or all tenants. Releases continue.

---

## 10. Roles and audit

| Action | Who |
|---|---|
| Assign or un-assign the feature, kill switch | ESTAVO Master only |
| Connection details, secrets, sandbox or live | Flexsource operator only |
| Service links (single or bulk) | Estate Administrator, Estate Manager |
| Rule settings, exemptions | Estate Administrator |
| Approve rule batches | President (or the role set) |
| Manual `pause` or `suspend` | Estate Manager, Estate Administrator (with a reason; President notified) |
| Manual `terminate` | President only, with approval and an attachment |
| Release ESTAVO's own hold | Whoever may place it, plus automatic releases |
| See the status panel | Estate staff with unit access. Residents see only their own notice |
| Set the collection mode and the ISP Paystack subaccount | Flexsource operator only, matching what the ISP set in NETAVO |
| Rejected internet payments, reconciliation report | Finance Office (estate), Flexsource operator |
| Username pattern, per-Block overrides, confirming auto-map matches | Estate Administrator (pattern), Estate Manager (confirm) |

**Audit:** every call is logged in **ISP Call Log** with:
- the ESTAVO user (`requested_by`), the reason and `client_reference`;
- the endpoint, the idempotency key, `dry_run`, the HTTP status and NETAVO's problem code;
- the request and response with secrets and tokens removed.

The log is append-only, with the Frappe version history on top.

---

## 11. Failure handling

- **An outbox for every write.** Each hold or release is an **ISP Hold** record with states `requested`, `awaiting_approval`, `queued`, `sent`, `confirmed` (or `failed`, `released_requested`, `released`). A background job sends `queued` and `released_requested` items with an **Idempotency-Key derived from the ISP Hold's ID and its action**, so a retry is safe.
- **Retries** use exponential backoff: 1, 2, 5, 10 and 30 minutes, then hourly for 24 hours. After 3 failures, the estate admin and Flexsource alerts are notified. After 24 hours, the item is `failed` and needs a person.
- **Never assume.** A hold counts only when NETAVO confirms it, through the webhook or a status read. Until then, the resident notice and the status panel say "pending".
- **4xx responses aren't retried.** 422 means fix the input; 409 means show the conflict; 423 means a NETAVO cap or kill switch, so wait and alert. **5xx responses and timeouts are retried.**
- **Token handling:** cache the token until shortly before `expires_in`. On a 401, refresh once, then mark the connection `failing`.
- **Contract isolation:** every NETAVO field name lives in one adapter module (`estate_ops/isp/netavo_adapter.py`), pinned to the contract version. The rest of ESTAVO uses its own names (`isp_service_id`, `hold_type` and so on). When the draft changes, only the adapter changes.

---

## 12. ESTAVO Master view (console)

- **v1 (read-only), a column per client:** the ISP connection (instance, sandbox or live, status), active ESTAVO holds, queued or failed calls, the time of the last success, errors in the last 24 hours, and the date of the last reconciliation and its differences.
- **v2 (actions):** assign or un-assign, connect or disconnect, kill switch (per tenant or global), wind-down.
- **Alerts** (the existing alert system): connection failing, outbox stuck, signature failures, reconciliation differences, NETAVO cap reached.

---

## 13. Answers to the brief's questions (section 4)

| Question | Answer |
|---|---|
| Should an ESTAVO licence expiry ever place internet holds? | **No, never.** On licence hold, automatic placing pauses and releases continue. When the licence ends, every ESTAVO hold is released (section 9). |
| Default `collection_mode` for new estates? | **`none`.** An estate moves to `shared` or `estate_exclusive` only by agreement with its ISP, and only once the ISP has a verified Paystack subaccount (the money is split straight to the ISP; section 8.1). Both modes are designed. |
| Which reason codes does ESTAVO need? | It uses `estate_dues_unpaid`, `vacated`, `security`, `legal`, `maintenance`, `owner_request`, `other`. **Proposed new:** `estate_access_hold` (mirrors ESTAVO's access hold), `estate_fine_unpaid` (fines kept separate from dues, for clearer resident messages), and `community_request` (a residents' association, not the estate management, asked for the hold; also requested by the Kingsbay design). `customer_request` is for residents asking the ISP, so ESTAVO doesn't use it. **Not proposed:** a rent-arrears code. Cutting a renter's internet over rent is legally risky, so it stays out unless a lawyer approves it. |
| IPv6 lookup now? | **No.** Links use the PPPoE username or ONT serial, stored as `service_id`. An IPv4 one-off lookup is useful; IPv6 can come later. |
| `services:force`? | **No.** ESTAVO refuses a connection that grants it. |
| Which webhooks? | Always: `hold.placed`, `hold.released`, `hold.completed`, `service.suspended`, `service.restored`, `service.cancelled`, `service.ended`, `outage.started`, `outage.resolved`. Collection modes add `payment.received` and `invoice.paid`; `estate_exclusive` adds `invoice.created` and `invoice.overdue`. Proposed new: `service.customer_changed`, `client.updated`, `hold.applied`, `hold.failed`. |
| Missing or awkward fields? | See section 14. |

---

## 14. Proposed changes to the NETAVO contract (for the NETAVO project)

1. **`GET /client`** (the same as the Kingsbay design's item 17): client name, granted scopes, data scope (estate or area, as **stable codes**), **`collection_mode`**, caps (per request, per day, remaining), allowed reason codes, allowed `billing_mode` values, termination settlement setting, contract version. Plus a **`client.updated`** event when the ISP changes any of these. Used by *Test connection*.
2. **`GET /holds`** across the client's scope, filtered by `state`, `client_reference` and `service_id`. Needed for nightly reconciliation, and to recover when a response is lost.
3. **Release by `client_reference`** (or look the hold up by it), so a client that lost `hold_id` can still release its own hold safely.
4. **A hold confirmation event.** `HoldResult.network_action` can be `queued`. Add `hold.applied` (network change done) and `hold.failed` (network change failed), both carrying `hold_id`.
5. **Walled-garden contact per hold or per client:** `resident_contact` (text up to 200 characters: estate office phone or email) and optionally `resident_message_key`. Then NETAVO's notice and ESTAVO's say the same thing.
6. **`service.customer_changed` event, and `external_ref` on Service:** let the client store its own reference on a service (`PUT /services/{id}/external-ref`, scoped to that client) so both sides can match units.
7. **Define `pause` vs `suspend`:** effect on the network, on billing, and on the resident notice. And what happens when a client places `suspend` over its own active `pause`: replace, or 409?
8. **Bulk:** return `cap_remaining` in dry-run results, and make the per-item idempotency rule explicit.
9. **Secret rotation:** two active client secrets during a change-over, and a webhook signing secret rotation endpoint with an overlap window.
10. **Problem codes:** publish the full `code` catalogue (`reason_required`, `cap_exceeded`, `kill_switch`, `out_of_scope`, `hold_exists` and so on).
11. **Rate limits:** `RateLimit-*` headers and 429 with `Retry-After`.
12. **Versioning:** a `Netavo-Version` response header, and a deprecation policy.
13. **Reason codes:** add `estate_access_hold` and `estate_fine_unpaid` (section 13).
14. **`ends_at`:** state the time zone rule (UTC, or with an offset), and whether an automatic release fires `hold.completed`.
15. **Payable amount:** `GET /services/{id}/payable`, returning the amount to clear, the amount to restore, and whether payment is accepted right now (false during a hold).
16. **Idempotent payments:** `GET /payments?client_reference=`, and have `POST /payments` return the existing payment (200) when a `client_reference` is repeated.
17. **Settlement report fields** per payment: `client_reference`, posted date, amount, payment method, **`external_payment_ref`** (the Paystack reference ESTAVO sends), duplicate flag. This allows three-way reconciliation with Paystack.
18. **`shared` mode duplicates:** say how NETAVO reports a flagged duplicate to the client: a field on Payment, an event, or a settlement line.
19. **Reason code `community_request`** (in addition to item 13).
20. **Events carry `client_reference`, `hold_id` and `previous_status`**, and NETAVO states how long Idempotency-Keys are retained (7 days or more is suggested).
21. **Data minimisation:** a `services:read:basic` scope without IP addresses, ONT serials or usage, for clients that don't need them.
22. **`dry_run` returns the customer-facing message** NETAVO will show on its walled garden.

Items 15–22 match items 3–17 of the Kingsbay design (`spec-addendum-netavo-integration.md` §12), so NETAVO receives one consistent set of requests from both ESTAVO codebases.

---

## 15. Data model summary (ESTAVO side)

New DocTypes, all inside the module and hidden unless it's assigned:
- **ISP Connection:** instance, environment, client_id, encrypted client_secret, status, scope label. Exactly one active.
- **ISP Service Link:** unit ↔ `service_id` (section 3).
- **ISP Rule:** type, enabled, thresholds, notice days, approval role, caps, quiet hours.
- **ISP Hold:** the outbox and local mirror (section 11).
- **ISP Event:** the webhook inbox, unique on `event_id`.
- **ISP Call Log:** the audit trail (section 10).
- **ISP Payment** (collection modes only): link, NETAVO customer, amount, Paystack reference, split code, `client_reference`, idempotency key, state (`collected`, `posting`, then `posted`, `rejected` or `failed`), NETAVO `payment_id`, allocations, `possible_duplicate`.
- **ISP Username Pattern:** a tenant default, with an optional override per Block. A blank pattern means no auto-mapping.

Extended:
- **Unit:** "never auto-hold" flag and reason; status panel.
- **Estate Settings:** an ISP section (contact text, quiet hours, announcement on outage).
- **Approval Request:** new type, ISP hold batch.
- **estavo-hooks:** a NETAVO connection map, the signing secrets, a deduplication store, `/netavo/webhook/<id>`.
- **Registry:** `features: [isp_netavo]` and `isp.connection_id`. No secrets.

---

## 16. Effort estimate (ESTAVO side)

In developer-days. Claude Code's real time has been far shorter; the earlier milestones took hours, not days.

| Part | Estimate |
|---|---|
| Entitlement, settings, connection, *Test connection*, never-print secret entry | 1.5 d |
| Adapter, outbox, retries, token cache, call log | 2 d |
| Service links: single, bulk import, lookup preview, review flags | 1.5 d |
| Rules engine: notice, preview, approval batches, caps, quiet hours, exemptions | 3 d |
| Unit page: status panel, manual holds, history | 1.5 d |
| Resident notices and portal states | 1 d |
| Webhooks in hooks (route, signature, dedupe, forward) and on the site | 1.5 d |
| Licence interplay, kill switch, wind-down, reconciliation | 1.5 d |
| Console v1 column and v2 actions | 1 d |
| Tests, including a **mock NETAVO server** built from the OpenAPI file | 2 d |
| Username pattern helper: preview, per-Block override, auto-map report and confirm | 1 d |
| Collection modes: `internet` pay purpose on hooks, split to the ISP subaccount, sweep exclusion, live payable amount, ISP Payment outbox, refusals, receipts | 3 d |
| Exclusive and shared extras: invoices and PDFs on the portal, invoice notices, the shared-mode paid check, duplicate flags | 1.5 d |
| Three-way reconciliation (Paystack ↔ ESTAVO ↔ `/settlements`) | 1 d |
| Manual chapters (A4 row, B section) and the runbook | 0.5 d |
| **Total** | **about 23 developer-days** (17 without the collection modes), plus a sandbox round once NETAVO exists |

The collection modes can ship in a second release. Holds and status (mode `none`) are useful by themselves.

**Prerequisites:** entitlements (phase 5), console v2 for the assignment UI (until then, assignment uses `ops/tenant.py`), and NETAVO sandbox availability.

---

## 17. Open points for Gabriel

1. **Pricing:** is ISP integration charged as an extra licence term (for example a monthly fee per tenant), or included? Proposed: an optional licence term, `isp_integration_monthly`, default 0.
2. **Default N for "dues unpaid"** (30 days proposed), and the notice period (7 days).
3. **Rent-arrears holds for rental clients:** excluded unless a lawyer approves.
4. **Outage announcements:** on by default when connected, or left to the estate?
5. **Flexsource fee on internet collection** (`isp_collection_fee_percent`): none, or a percentage agreed with each ISP? If one is charged, who bears it: the ISP, or the resident as a surcharge?
6. **Release order:** ship holds and status (mode `none`) first, and the collection modes in a second release?
