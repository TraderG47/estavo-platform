# Phase 5: online payments (Squad bank transfer)

Design and decisions: `~/estate-erp/docs/phase5-squad-payments.md`. Spec: §9. The v1 reference
plugin is read-only in `~/estate-erp/reference/squad-v1/` and is never installed or copied.

## Switches (all per Company, in Estate Settings, System Manager only)
| Setting | Meaning |
|---|---|
| Active payment gateway account | which Payment Gateway Account new transfer sessions use |
| Payment mode | **Off** (no Pay button anywhere; webhooks for sessions already issued are still processed), **Demo** (sandbox account only; Pay button for the Demo testers, "DEMO - no real money" banner), **Live** (live account only; every resident) |
| Demo testers | users who see the Pay button in Demo mode |
| Processing fee %, cap, VAT on the fee | the surcharge the payer adds on top |
| Minimum for "Pay another amount", Pay ahead months (1-12), Transfer window (5-1440 min), Payments email | as named |

A mode that does not match the active account's environment is refused (live money never runs on the
sandbox key, nor the reverse). Changes are logged in **Gateway Change Log** and emailed to the System
Managers (held back while the notifications master switch is off).

## Gateway account
Desk > **Payment Gateway Account**: label, provider, environment, mock mode, secret key (encrypted,
never shown again), a read-only **webhook URL** to paste into that merchant's Squad dashboard (done by
hand; nothing here changes a Squad dashboard), and **Test connection** (one harmless call; in mock mode
it calls nothing). A `sandbox_sk_` key only on a sandbox account, an `sk_` key only on a live one.

Load a key from a file without ever printing it:

    bench --site portal.kingsbayestate.com.ng load-gateway-secret "Flexsource - Squad sandbox" \
        --file ~/gitops/secrets/squad-flexsource-sandbox.env     # file must be chmod 600

## Mock testing (test-estate.local only)
Mock mode issues a fake transfer account and makes no Squad call. To "pay" a session:

    bench --site test-estate.local squad-test-webhook <our reference> [--status SUCCESS|MISMATCH|EXPIRED] [--amount N]

It signs with the account's own key and goes through the real webhook code; it refuses an account that is
not in mock mode.

## What happens to a payment
1. The payer opens the pay page, chooses a unit and what to pay, sees the breakdown, and confirms. One
   transfer session (Gateway Transaction, `KBE-<unit>-<time>-<rand>`) is issued; a live session for the
   same unit and purpose is reused.
2. Squad's webhook arrives (`/api/method/estate_ops.payments.squad.webhook?account=<name>`), is verified
   with the key of the account in its URL, and is stored raw in **Gateway Event** before anything else.
3. Exact amount: one Payment Entry into **Squad Clearing (<account>)**, against the invoices the payer
   chose; the surcharge and its VAT go to **Payment Processing Fees Recovered** and **VAT on Processing
   Fees**. Wrong amount: **MISMATCH** (Squad's bank refunds the payer; the session stays open).
4. The unit's status is re-run (a suspended unit that reaches the threshold is restored) and the receipt
   is sent (subject to the notifications switch).
5. Every 10 minutes a job asks Squad about sessions past their expiry (missed webhooks); an unposted
   payment is retried from its stored event and, after 5 tries, emailed to the System Managers.

## Reconciling with the bank
Squad settles the next day. Record it as a transfer from **Squad Clearing (<account>)** to the bank
account and match it in **Bank Reconciliation**. Squad's own fee is booked to **Payment Gateway Charges**
at that point. The **Squad Clearing balance** card on the Estate Accountant workspace is what Squad still
holds for the estate.
