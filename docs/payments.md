# Online payments (Paystack, through estavo-hooks)

The design is in `docs/spec-multitenancy.md` sections 4.1 and 6. This page is the working summary.

## Who holds what

- **estavo-hooks** (one service for every estate) holds the Paystack secret key, receives every Paystack webhook,
  keeps the platform ledger and forwards each event, signed, to the estate it belongs to.
- **An estate's site** holds no Paystack key. It asks estavo-hooks to start a payment, and it posts the payment when
  estavo-hooks forwards the event (or when its own check finds the payment). Its credential for estavo-hooks is
  `estavo_hooks_token`, installed by `ops/tenant.py hooks-credential <tenant>`.

## Switches (per Company, in Estate Settings)

- **Payment mode**: Off, Demo (named testers only, a banner on every page) or Live.
- **Active gateway account**: the Estate Payment Gateway the site uses (test or live).
- **Transfer window** (15 to 480 minutes), custom-amount limits, pay-ahead cap, the payments email.

## What happens to a payment

1. The payer chooses what to pay on the portal. The site creates a Gateway Transaction with our reference
   (`<ABBR>-<unit>-<time>-<random>`, the prefix being the tenant's company abbreviation) and asks estavo-hooks to
   initialise a Paystack checkout with the estate's subaccount and Flexsource's `transaction_charge`.
2. The payer is sent to Paystack's checkout (card, bank transfer, USSD) and back to the portal.
3. Paystack sends `charge.success` to estavo-hooks. It checks the signature and source address, stores the event,
   records both shares from `fees_split`, and forwards the event to the site that owns the prefix.
4. The site verifies the payment through estavo-hooks, then posts the Payment Entry as the "Payment Gateway" service
   user (`payment.gateway@estavo.example`) and books Paystack's fee and Flexsource's share in a Journal Entry.
5. If the webhook never arrives, the site's own check (every few minutes) verifies open sessions and posts what
   Paystack confirms, under the same rules: confirmed success, NGN, our reference, the exact amount, nothing recorded
   yet. Anything else is flagged for a person, never posted.

## Reports

- **Gateway Transactions**: every attempt, its status, our reference and Paystack's reference.
- **Collections and Fees**: per month, gross collected, Paystack's fees, Flexsource's share and the estate's net.
- **Subscriber Payment Log**: one subscriber's attempts with both references.

## Mock testing (test sites only)

A gateway account with **Mock mode** on never calls estavo-hooks. `bench --site <test site> paystack-test-webhook`
signs a mock event with the site's own credential and sends it through the real code path.
