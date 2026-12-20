# estavo-hooks: per-estate payment set-up

estavo-hooks is the only code that talks to Paystack (spec sections 4.1, 6 and 9.5). Run the commands below as ESTAVO Master on
billing-main, through `ops/tenant.py`. None of them ever prints a key.

## 1. Keys (once per environment)
```
ops/tenant.py paystack-key test        # asks for the key without echo; refuses an sk_live_ key
ops/tenant.py paystack-key live        # refuses an sk_test_ key
```
Stored as `~/estavo-stack/secrets/hooks/paystack-<env>.env` (mode 600). Each environment has its own webhook URL, to register in
Paystack's settings: `https://hooks.flexsourceltd.com/paystack/webhook/test` and `.../live`.

## 2. An estate's bank account and subaccount
```
ops/tenant.py paystack-subaccount create <tenant> --business-name "<Estate>" --bank-code <code> --account-number <number>
```
This **creates nothing**. It asks the bank who holds the account (`GET /bank/resolve`) and prints the name. Check it is the estate's
account, then repeat with the name:
```
ops/tenant.py paystack-subaccount create <tenant> ... --confirm-name "<the name the bank gave>"
```
The name must match (case and spacing ignored). The bank code, the account name, the masked account number, who did it and when are
kept with the subaccount. The subaccount belongs to the tenant's current environment (test or live): a test subaccount is never used
on live.

Paystack holds a new subaccount's first payout until it is verified on its dashboard. Live payments stay off until it is
(`ops/tenant.py paystack-subaccount refresh <tenant>` reads the state).

## 3. The split's status
A tenant's split is **not configured** (no subaccount), **active** or **disabled**.
```
ops/tenant.py paystack-subaccount status <tenant>
ops/tenant.py paystack-subaccount disable <tenant> --reason "<why>"    # stops every collection for the estate
ops/tenant.py paystack-subaccount enable  <tenant> --reason "<why>"
ops/tenant.py paystack-subaccount set <tenant> --code ACCT_x --reason "<why>" [--verified]   # an existing subaccount
```
Only the Master can run these. A disabled or missing split never falls back to a charge without a split: the site is told "payment
split is disabled" and no payment starts. The one exception is test payments on a staging tenant while Paystack's KYC is pending
(spec 6, phase 3b): the tenant must be `staging: true`, on environment `test`, with `allow_no_subaccount: true`, a test key installed
and no subaccount at all. Anything else fails closed.

## 4. The history
```
ops/tenant.py paystack-subaccount history <tenant>
```
Every change to a tenant's payment configuration (creation, verification, status, replacing the subaccount) is a row in an append-only
table: who, when, the environment, the account details (number masked) and the reason. Switching a tenant between test and live is
logged separately (`ops/tenant.py paystack-environment`, in the registry and `master-actions.jsonl`).

## 5. Alerts
When a payment event reaches a tenant's reference with another estate's subaccount, or a test payment for a live tenant (or the
reverse), estavo-hooks keeps the event unrouted, logs `PAYMENT ALERT` and records an alert.
```
ops/tenant.py payment-alerts                              # the open ones
ops/tenant.py payment-alerts --ack <id> --note "<what you found>"
```
`ops/license.py digest` also reports how many alerts are open.

## 6. Which Paystack mechanism a payment uses
- Licence models A and C: the estate's subaccount, `transaction_charge: 0`, `bearer: subaccount` (the estate bears Paystack's fee).
- Model B (phase 3a): a per-payment split group with `bearer_type: all-proportional` (spec 9.5).
- Card: Paystack's hosted checkout (`/v1/initialize`, cards only). Bank transfer: a one-time account from the Charge API
  (`/v1/transfer`), shown on the estate's own page.
