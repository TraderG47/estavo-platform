# A6 · Payments (Paystack)

Applies to: main, 31 Dec 2026  ·  Status: DRAFT for review (batch 4)

One service, **estavo-hooks**, holds the Paystack secret key, receives every Paystack webhook, keeps the platform ledger and forwards each event, signed, to the estate it belongs to. A tenant site holds **no** Paystack key: it asks estavo-hooks to start, verify or refund a payment, using its own credential (`ops/tenant.py hooks-credential <tenant>`, A2). A resident's payment settles straight to the estate's own Paystack subaccount; Flexsource receives only its own share (the sweep, A5) and never the client's.

## Paystack test and live; keys (file names only)
_Status: **Live** in test mode; live payments wait for Paystack KYC and a verified subaccount_

- Each tenant is on `test` or `live` (registry `payments.environment`, default test). The two never mix: every ledger row carries its environment, and a tenant on one environment is refused the other's key.
- **Key files** (in `~/estavo-stack/secrets/hooks/`, mode 600, never printed): `paystack-test.env` (an `sk_test_…` key) and `paystack-live.env` (an `sk_live_…` key). Each holds one line `PAYSTACK_SECRET_KEY=…`. estavo-hooks refuses a file whose key is of the other kind.
- Install a key without echoing it: `ops/tenant.py paystack-key test` or `live` (asked on the terminal, never shown). `ops/tenant.py paystack-key migrate` moves the old single-file key to `paystack-test.env`.
- **Switch a tenant to live:** `ops/tenant.py paystack-environment <tenant> live --confirm --requested-by "<who asked>"`, only on Gabriel's word naming the tenant. It refuses without a live key and, for a real payment, without a verified subaccount.
- **Look at the setup** (read-only): the hooks CLI inside the container shows the keys' state, each tenant's environment and subaccount, and open alerts. From `~/estavo`:

```
ops/stack.sh exec -T hooks /home/frappe/frappe-bench/env/bin/python -c "import sys; sys.path.insert(0, '/home/frappe/frappe-bench/apps/estate_ops/services/hooks'); from estavo_hooks.cli import main; main(sys.argv[1:])" status
```

  The same line with `unrouted`, `retry-forwards`, `statement [<tenant>]` or `run-jobs` in place of `status` runs those commands (below and A5). `ops/tenant.py` wraps the ones you use most (`paystack-subaccount`, `payment-alerts`, `wallet*`, `platform-setting*`, `statements`). `GET /health` on the hooks internal port shows which keys are installed (`ok`, `none` or `mismatch`), never a value.

## Webhooks (`/paystack/webhook/test`, `/live`)
_Status: **Live**_

Paystack posts to `https://hooks.flexsourceltd.com/paystack/webhook/test` (test dashboard) or `/live` (live dashboard). The public listener accepts a post only from Paystack's published addresses (the three IPs, read from the client address NPM passes as `CF-Connecting-IP` when the request arrives through NPM) with a valid `x-paystack-signature` computed with the matching environment's key. Anything else, and every other path, gets the same bare 404. A good event is stored raw, routed to its tenant by the reference's prefix (or by the dedicated account where that is on), and forwarded to that site signed with the site's own credential. The ingress path is in `docs/npm-cloudflare-hooks.md`.

**NETAVO's webhook (`/netavo/webhook/<connection-id>`) is different.** The Paystack address check does not apply to it: NETAVO is judged by its signature alone (the connection's secret, a 5-minute window), from any address. A source address is only logged. A POST with an unknown connection, a bad signature or a bad body gets the same bare 404; a stored event gets 200. **`/netavo/webhook` must be in the Cloudflare skip rule** (the rule that lets Paystack's posts past Cloudflare's bot and challenge checks), or Cloudflare may challenge NETAVO's posts before they reach hooks. Gabriel adds it before the first live NETAVO connection. Checked 31 Dec 2026 from two places outside the container, Gabriel's Mac and a server (docker-server): `POST https://hooks.flexsourceltd.com/netavo/webhook/test-unknown` answered `HTTP/2 404`, `text/plain`, 9 bytes both times: hooks' own bare 404 reached through Cloudflare and NPM, with no challenge page. Repeat that probe after the skip rule is added and after any Cloudflare change: a challenge page or a 403 means the rule is missing.

## Subaccounts: create, refresh, set, disable
_Status: **Live**_ (creating real ones needs Paystack KYC to clear; the test subaccount made on the dashboard works)

```
ops/tenant.py paystack-subaccount create <tenant> --business-name N --bank-code C --account-number A      # first: asks the bank who holds the account, creates nothing
ops/tenant.py paystack-subaccount create <tenant> ... --confirm-name "NAME AS THE BANK ANSWERED"           # then creates it
ops/tenant.py paystack-subaccount refresh|status|history <tenant>
ops/tenant.py paystack-subaccount set <tenant> --code ACCT_x --reason R [--verified]                      # record one made on the dashboard
ops/tenant.py paystack-subaccount disable|enable <tenant> --reason R
```

The bank's answer for the account is checked **before** anything is created: the name you confirm must match what the bank returned. A reason of at least three characters is required for every change, and `history` lists every payment-configuration change with who and when. Paystack holds a new subaccount's first payout until you verify it on Flexsource's dashboard; live payments stay off until it is verified. **Disabling a split stops collections for that estate** (it never falls back to a payment without a split).

## Split groups
_Status: **Live**_

For each online payment to a Flow client, estavo-hooks makes a per-payment split group before the payment starts: the client's subaccount receives the payment less Flexsource's computed share, and Flexsource's account receives that share and nothing else (A5, the sweep). Paystack's fees are borne proportionally. The group is deactivated if the payment fails or is abandoned. Annual, Own, flat and no-sweep payments go with no share to Flexsource.

## Rent payments go to the building's payee

A rental building has its own payee, a Paystack subaccount set through the payee box and approved by the Estate President (`ops/tenant.py` does not make it; estavo-hooks does, and keeps it in its append-only `building_payees` table). A rent payment is started with the building's NAME, never an account: estavo-hooks takes the subaccount from its own record, so no site can name an account of its own choosing, and it records which payee code each rent reference was started with (`rent_payments`, append-only). Consequences to know when you read a payment:

- A building with no active payee cannot be paid online (409: "this building has no payee yet"); on live a payee still awaiting Paystack's verification is refused too.
- A change of payee makes a new subaccount; a payment already started keeps the one it began with, and verify and the webhook check against that record.
- Verify and the webhook refuse a rent payment that landed in any other subaccount, and an ordinary payment that landed in a building's payee (an alert "subaccount does not match").
- The sweep (the licence credit's `percent_of_rent` share) is a split group that pays the payee its part and the main account only the share; nothing else can fall to the main account.
- Rent carries no processing surcharge, and Paystack's fee is borne by the payee's subaccount.
- In the estate's books the payment is recorded against the rent invoice and then moved on in one journal entry from the Paystack clearing account to *Rent Payable to Owners* (Q66).

## Pay with Transfer
_Status: **Live** (a completed transfer cannot be tested in Paystack's test mode)_

Paystack's Charge API gives a one-time account number for the payment, which the site shows on its own page with the amount and a countdown; the payer pays from their bank app, and the page polls or the payer chooses "I've paid". The window is the estate's *Transfer window (minutes)* setting. The same checks and the same split as a card payment apply. The dedicated virtual account route (DVA) exists in code but is off until Paystack confirms it needs no BVN.

## Safeguards (3e)
_Status: **Live**_

- The bank resolves the account name before a subaccount is created (above).
- `split_status` is `active`, `disabled` or `not_configured`; only the Master changes it, and each change is logged.
- A payment whose subaccount or environment does not match what is on record is **recorded but never posted**, and a `payment-alerts` entry is raised (the Master is told in the alert): `ops/tenant.py payment-alerts` lists them and `--ack N --note TEXT` closes one.
- The no-split exception for test tenants is fail-closed: a test payment without a subaccount is allowed only while Paystack KYC is pending and only in test; a live payment without a verified subaccount is refused.

## Unrouted payments and `retry-forwards`
_Status: **Live**_

A webhook whose reference prefix matches no tenant is stored and listed, never posted. With the hooks CLI line above: `unrouted` lists them, and `retry-forwards` re-sends any event that could not be delivered to its site (a site down, a bad answer); forwarding also retries by itself. Nothing is lost: the event is stored first.

## Reconciliation
_Status: **Live**; after an outage or a restore, `ops/tenant.py paystack-reconcile` finds and re-applies what is missing_

Each estate's site runs its own **missed-payment check** every few minutes (Estate Settings, set by Flexsource: *Missed-payment checks on*, *Check every (minutes)*): it verifies open payment sessions through estavo-hooks and posts what Paystack confirms, under the same rules (a confirmed success, NGN, our reference, the exact amount, nothing recorded yet). Anything else is flagged for a person, never posted. The same check runs after a restart or deploy and just before the 1st-of-month suspension run. After a long outage of the webhook path, or after a restore, run `ops/tenant.py paystack-reconcile <tenant> --since <date>`: it lists the successful Paystack payments of that tenant that no stored event records, and with `--apply` re-applies each through the same path as a webhook (stored, shares and sweep recorded, forwarded to the site). It is safe to repeat. Also check `unrouted`. Numbers already sent to clients are never reused after a restore: A8 and the runbook explain the floors.

## Refunds: current rule; Q8 still open
_Status: **Live** (split-payment refunds: open question)_

A refund is made through estavo-hooks against the original reference and is recorded in the ledger with who asked. The estate's books reverse both legs, and refunds above the estate's threshold wait for the Estate President (B1). **How Paystack allocates a refund on a split transaction between the main account and the subaccount is still unanswered (Q8)**; until Paystack answers, refund a split payment only after checking the amounts with Paystack, and never take a refund from a client's credit or sweep.

## Test or live, from the console
_Status: **Live for test; live is NOT approved**_

Console > Actions > **Payments: test or live**. Going back to test needs nothing more. **Going live needs the Paystack KYC to have cleared and Gabriel's word naming the client**, then the words `LIVE <client>`; the command still refuses a client without its live subaccount. Until then every client, staging or real, stays on test and no live key is loaded.

## Rent goes to the building's payee, not to the estate
Rent a renter pays online is split at collection to the building's own payee (set and changed only with the Estate President's approval); ESTAVO's sweep is taken from the part that is not rent. The estate's clearing account never holds rent: it is moved straight to the liability *Rent Payable to Owners*. Rent paid offline stays with the estate until the Finance Office hands it over, and the *Rent held for owners* report shows what is held (client chapter B8).
