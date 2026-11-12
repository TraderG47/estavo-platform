# Phase 5: online payments (Squad bank transfer)

Design and decisions: `~/estate-erp/docs/phase5-squad-payments.md`. Spec: §9. The v1 reference
plugin is read-only in `~/estate-erp/reference/squad-v1/` and is never installed or copied.

## Switches (all per Company, in Estate Settings, System Manager only)
| Setting | Meaning |
|---|---|
| Active payment gateway account | which Estate Payment Gateway new transfer sessions use |
| Payment mode | **Off** (no Pay button anywhere; webhooks for sessions already issued are still processed), **Demo** (sandbox account only; Pay button for the Demo testers, "DEMO - no real money" banner), **Live** (live account only; every resident) |
| Demo testers | users who see the Pay button in Demo mode |
| Processing fee %, cap, VAT on the fee | the surcharge the payer adds on top |
| Minimum for "Pay another amount", Pay ahead months (1-12), Transfer window (15-1440 min), Payments email | as named |

A mode that does not match the active account's environment is refused (live money never runs on the
sandbox key, nor the reverse). Changes are logged in **Gateway Change Log** and emailed to the System
Managers (held back while the notifications master switch is off).

## Gateway account
Desk > **Estate Payment Gateway** (not ERPNext's own "Payment Gateway Account", which is a different doctype; ours was
renamed to avoid the clash): an **ID** (a short slug such as `squad-sandbox` or `squad-live`, set once; it is the record's name), a **label**
(what people see: "Squad - Sandbox", "Squad - Live"), provider, environment, mock mode, secret key (encrypted,
never shown again), a **Merchant (desk note)** saying which merchant's Squad account the key belongs to (currently Flexsource's
sandbox account; for staff only, never used by the system), the **Estate bank account in ERPNext (for reconciliation)**
(optional: the bank account in the estate's books that Squad pays out into, used only to match payouts in Bank Reconciliation;
where Squad actually pays out is set on Squad's website; blank on the sandbox gateway), and the read-only **webhook URL**
(the same on every record) to paste into that merchant's Squad dashboard (done by
hand; nothing here changes a Squad dashboard), and **Test connection** (one harmless call; in mock mode
it calls nothing). A `sandbox_sk_` key only on a sandbox account, an `sk_` key only on a live one.

Load a key from a file without ever printing it:

    bench --site portal.kingsbayestate.com.ng load-gateway-secret squad-sandbox \
        --file ~/gitops/secrets/squad-sandbox.env     # file must be chmod 600

## The transfer-account pool
Every payment in progress holds one Squad transfer account (a "pool account") for its transfer window, so the **size of the pool
limits how many residents can pay at the same moment**. v1 had `create-pool` and `pool-status`; both are ported.

* **Target pool size** (on each Estate Payment Gateway, System Manager only; nothing is hard-coded): how many transfer accounts
  this gateway keeps ready. Suggested: 5 on `squad-sandbox`; the live gateway's value is set at go-live.
* **Pool accounts created** and **Last pool top-up** (read-only on the gateway): our own running count and time. Squad has no
  endpoint that lists pool accounts, so this is a record of what was provisioned through this system, not Squad's number.
* **Top up pool to target** (button, System Manager, asks for confirmation): provisions the shortfall in the background. The same
  logic as the command:

      bench --site portal.kingsbayestate.com.ng squad-create-pool <gateway> [N]
      bench --site portal.kingsbayestate.com.ng squad-pool-status <gateway>

  `squad-create-pool` calls `POST /virtual-account/create-dynamic-virtual-account` with body `{}` (as v1: never `[]`), 250 ms apart,
  shows and logs each result (never a key), and records the count. With `N` it creates exactly N; without it, enough to reach the
  target. `squad-pool-status` asks Squad on a best-effort basis (`GET /virtual-account`, `/virtual-account/list`) and says
  **UNKNOWN** plainly when Squad cannot tell; it creates nothing.
* **When the pool is exhausted** (Squad refuses a new transfer account because none is free): the resident sees "Payments are busy,
  please try again in a few minutes."; the attempt is recorded as a **FAILED** Gateway Transaction with Squad's reason; the System
  Managers get one alert an hour (a staff alert, sent even with notifications off) suggesting a top-up. Any other failure (for
  example "not profiled for this feature") gets a generic message, a FAILED record and an Error Log entry, and no pool alert.
  Squad does not document the exhaustion wording, so it is matched loosely (`pool.EXHAUSTED_HINTS`) and will be tightened once the
  real message has been seen.

## Go-live checklist (switching to Live payments)
Do these in order; nothing here is done by the system on its own.
1. A **live** Estate Payment Gateway exists (`squad-live`, label "Squad - Live", environment live), its key loaded with
   `load-gateway-secret` from `~/gitops/secrets/squad-live.env` (an `sk_` key; never a `sandbox_sk_` key), and Squad has profiled the
   live merchant account for dynamic virtual accounts.
2. The live Squad dashboard's webhook is set, by hand, to the one permanent URL (no `?account=`).
3. **Set Target pool size on Kingsbay's live gateway and run 'Top up pool to target' before switching Payment mode to Live.**
4. Optional: fill in *Estate bank account in ERPNext (for reconciliation)* so Squad payouts can be matched in Bank Reconciliation.
5. Confirm the VAT-on-fee setting with the tax adviser, and that two-factor is enforced for System Users (see `roles.md`).
6. Only then, in Estate Settings: **Active payment gateway account** = the live gateway, then **Payment mode** = Live (the app refuses
   Live on a sandbox account). Make one small real payment and check it end to end (Gateway Transaction, Payment Entry, receipt,
   ledger) before telling residents.

## The one permanent webhook URL
    https://portal.kingsbayestate.com.ng/api/method/estate_ops.payments.squad.webhook

The same for the sandbox and the live Squad account: **no `?account=` and no merchant or account name**. Squad's dashboard
(sandbox and live each have their own) is set to this address once and never changes.
* The payment is found by its `merchant_reference` (our `KBE-...` reference) and verified with the key of **the account that
  issued that session**, whatever the estate's active account is now. A signature from any other account is refused (401).
  A session still in flight when the estate switches from sandbox to live is therefore still paid correctly.
* An unknown reference is acknowledged ("unknown reference", raw event stored) only if the active account's key vouches for
  it; otherwise 401.
* A stray `?account=` is still accepted but ignored and never shown anywhere.
* **Switching from Demo to Live happens only in Estate Settings** (Active payment gateway account + Payment mode), never in the URL.

## Rejected webhooks (bad or missing signature)
A rejection is **not an application error**, so it never goes to the Error Log. Each one is a **Gateway Event** with status
`REJECTED_SIGNATURE`, the client IP (the real visitor address, via `CF-Connecting-IP`; see `real-client-ip.md`), the time, the
reference and the reason ("bad signature", "missing signature", with "unknown reference" or the issuing session). Nothing that
looks like a key is ever stored: key prefixes (`sk_...`, `sandbox_sk_...`) and long unbroken tokens (hex signatures, base64) are
replaced by `[redacted]`, and the signature header itself is never kept. At most 1,000 are stored an hour; they are trimmed after 90 days.

* **Burst alert:** more than **10 rejections in an hour** (editable: Estate Settings > Payments > *Webhook rejections that raise an
  alert*) sends the System Managers **one** alert (top addresses, latest references; never a key), at most one an hour, even when the
  notifications switch is off (it is a staff alert).
* **Smoke tests:** a test run on this server sends the header `X-Estate-Smoke-Test: 1`. It is honoured **only when the request
  really comes from this machine (loopback)**, so nobody outside can use it to hide a flood. Such events are recorded with
  *Smoke test* ticked, are never counted towards a burst and never alert. Example:
  `docker exec estate-erp-backend-1 curl -s -o /dev/null -w '%{http_code}' -X POST -H 'Host: portal.kingsbayestate.com.ng' -H 'X-Estate-Smoke-Test: 1' -H 'Content-Type: application/json' -d '{"merchant_reference":"KBE-SMOKE"}' http://localhost:8000/api/method/estate_ops.payments.squad.webhook`
  (expect 401).

## Alerts and who gets them
- **Staff alerts** (a key, environment, mock-mode, enabled, payment-mode or active-account change; a payment that could not
  be posted after 5 tries; a burst of rejected webhooks) go to the System Managers **even when the notifications switch is off**. The key is never in them.
- **Messages to residents** (receipts, reminders, and so on) still follow the switch.
- The Estate Accountant's daily list of expired, wrong-amount and needs-review sessions follows the switch.
- If Squad's own record shows a SUCCESS with **no amount, or a different amount**, nothing is assumed or posted: the session
  becomes **NEEDS_REVIEW**, is not retried automatically, and is in the Accountant's daily list.

## Demo mode and pay links
A `/p/<token>` link shows Pay in Demo mode only if the link's customer is on the account of a Demo tester; for everyone else it
shows nothing.

## Pay ahead for several units
A customer billed monthly charges on **more than one unit** pays ahead in whole months of the **total** of those charges (the cap
is `advance_months_cap` months of that total). One-unit customers: unchanged.

## Mock testing (test-estate.local only)
Mock mode issues a fake transfer account and makes no Squad call. To "pay" a session:

    bench --site test-estate.local squad-test-webhook <our reference> [--status SUCCESS|MISMATCH|EXPIRED] [--amount N]

It signs with the account's own key and goes through the real webhook code; it refuses an account that is
not in mock mode.

## What happens to a payment
1. The payer opens the pay page, chooses a unit and what to pay, sees the breakdown, and confirms. One
   transfer session (Gateway Transaction, `KBE-<unit>-<time>-<rand>`) is issued; a live session for the
   same unit and purpose is reused.
2. Squad's webhook arrives (the one permanent URL, below), is verified
   with the key of the account in its URL, and is stored raw in **Gateway Event** before anything else.
3. Exact amount: one Payment Entry into **Squad Clearing (Sandbox)** / **Squad Clearing**, against the invoices the payer
   chose; the surcharge and its VAT go to **Payment Processing Fees Recovered** and **VAT on Processing
   Fees**. Wrong amount: **MISMATCH** (Squad's bank refunds the payer; the session stays open).
4. The unit's status is re-run (a suspended unit that reaches the threshold is restored) and the receipt
   is sent (subject to the notifications switch).
5. Every 10 minutes a job asks Squad about sessions past their expiry (missed webhooks); an unposted
   payment is retried from its stored event and, after 5 tries, emailed to the System Managers.

## Who posts a payment: the "Payment Gateway" service user
A webhook has no logged-in user and the scheduler is Administrator; neither posts money. The whole processing chain
(store the event, post and submit the Payment Entry, update the Gateway Transaction, restore a suspended unit, queue the
receipt, and the 10-minute query and retry jobs) runs inside `estate_ops.payments.service_user.as_gateway()` as the user
`payment.gateway@kingsbayestate.com.ng` ("Payment Gateway"), so every record's owner/modified-by reads "Payment Gateway".
* System User, **no password, login disabled, no API key**: nobody can log in as it (not by password, not by the email link).
* Roles: the standard **Accounts User** and the narrow **Payment Gateway Service** (read Unit and Estate Settings; read/write/create
  Gateway Transaction and Gateway Event). It has a User Permission for the estate's Company. Created and kept in order by
  every `bench migrate` (`payments.setup.after_migrate`).
* Never Administrator. It is not "staff" in the self-dealing sense, so it is not refused on a staff household's account; its
  actions there are logged as usual ("Done by Payment Gateway" in the Staff Action Log).
* Tests drive the real endpoint as Guest and the jobs as the scheduler (`TestServiceUserAndRealEndpoint`); ordinary webhook
  tests also fire as Guest now.

## Transaction ids, per subscriber
* **Payment Entry** (every gateway payment): ERPNext's **Reference No** = Squad's transaction reference (`REF...`), **Reference Date** = the
  payment date from Squad's webhook (the posting day if Squad gave none), so it shows in the General Ledger, Statement of Account and Bank
  Reconciliation. Our reference (`KBE-...`), the Gateway Transaction link, sender name, sender bank (Squad's webhook has none) and the Unit
  are in their own fields. A payment found by the expiry check (no webhook) has no Squad id: our reference stands in. Recording a payment by
  hand in **Bank Transfer** or **Squad** mode (or any Bank-type mode) needs a Reference No.
* **Gateway Transaction**: always linked to Customer and Unit; both references; **Status history** (every change, timestamped:
  PENDING, MISMATCH, SUCCESS, EXPIRED, FAILED, NEEDS_REVIEW). Failed and expired attempts are kept; nothing in the app deletes a Gateway Transaction.
* **Customer** and **Unit** have a Payments connections section (Gateway Transactions and Payment Entries).
* Desk report **Subscriber Payment Log** (customer, unit, dates, status; exportable; Estate Accountant, Estate Manager, System Manager).
  The receipt column is the resident's portal receipt link (it opens for that resident's login).
* Residents: the Payments page (also lists failed and expired attempts), the receipt (web and PDF), the WhatsApp/email receipt
  (`KBE-... (Squad REF...)`) and the statement all show both references.

## The Squad sandbox, as seen in the first real test (2026-11-12)
See `docs/squad-sandbox-payloads.md` in estate-erp. Squad's simulate call refuses a wrong amount (400), so a real MISMATCH cannot be made in the
sandbox (automated tests only). The re-query rows carry **no amount** and their `transaction_reference` is *our* reference, so a missed webhook
found by the 10-minute job always lands in NEEDS_REVIEW for a person to confirm in the Squad dashboard (the job never assumes an amount).

## Reconciling with the bank
Squad settles the next day. Record it as a transfer from **Squad Clearing (Sandbox)** / **Squad Clearing** to the bank
account and match it in **Bank Reconciliation**. Squad's own fee is booked to **Payment Gateway Charges**
at that point. The **Squad Clearing balance** card on the Estate Accountant workspace is what Squad still
holds for the estate.
