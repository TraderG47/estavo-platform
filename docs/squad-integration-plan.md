# Squad payment gateway — plan (not built yet)

Per the brief: plan this now, build it after the WhatsApp phase. Nothing
below is implemented — `PAY` and the `/my-estate/pay` page currently fall
back to static virtual-account custom fields or the estate's own bank
account (see `README.md`), both designed so adding Squad later doesn't
require changing those call sites.

## Flow

1. **Payment Request** (ERPNext's own doctype) created for the Customer's
   outstanding Sales Invoice(s) — either on demand (resident taps "Pay now")
   or proactively when an invoice is raised.
2. **Squad checkout** — create a Squad virtual account or standard checkout
   session via their API using the Payment Request's amount/reference;
   redirect the resident there from `/my-estate/pay`.
3. **Webhook** (`estate_ops.squad.webhook`, mirroring the WhatsApp webhook's
   shape):
   - **Verify HMAC over the raw request bytes** before parsing anything —
     same pattern as the WhatsApp webhook's `X-Hub-Signature-256` check,
     proven in v1 (estate-platform) for its own payment webhook.
   - **Row-lock for idempotency**: `SELECT ... FOR UPDATE` on the Payment
     Request (or a dedicated `Squad Transaction` log row keyed by Squad's
     transaction reference) before acting, so a retried/duplicate webhook
     delivery can't double-post the payment — also proven in v1.
4. On verified success: create/submit a **Payment Entry** against the
   Customer's outstanding invoice(s) (reusing ERPNext's own reconciliation,
   not hand-rolled).
5. **Receipt sent on WhatsApp and email** — reuses `whatsapp.pdfs.get_receipt_pdf`
   + `whatsapp.client.send_pdf` (already built for the `RECEIPT` command) and
   frappe's standard Payment Entry print format for the email copy.

## What this replaces once built

- `Customer.virtual_account_number/_bank/_name` custom fields become
  populated automatically by Squad's own virtual-account creation (DVA) API
  instead of being filled in by hand.
- `PAY`'s and `/my-estate/pay`'s fallback-to-bank-account branch stops being
  the common case, but stays as the fallback for estates/residents without
  a Squad account yet — no call-site changes needed, just the data source
  for `virtual_account_number` shifting from manual to automatic.
