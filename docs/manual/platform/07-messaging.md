# A7 · Messaging: e-mail and WhatsApp

Applies to: main @ 1249f42, 26 Dec 2026  ·  Status: DRAFT for review (batch 3)

## Email: Google Workspace setup, the three sender roles, display names, Reply-To rules, the footer setting
_Status: **Live**_

**One credentials file** drives all outgoing e-mail: `~/estavo-stack/secrets/sites/smtp.env` (mode 600; create it by hand with `umask 077` and `nano`, never paste it into chat). It holds `SMTP_HOST` (default `smtp-relay.gmail.com`), `SMTP_PORT` (587, STARTTLS), `SMTP_LOGIN` (the Workspace user), `SMTP_KEY` (its app password) and the three from-addresses `MAIL_FROM_ALERTS`, `MAIL_FROM_BILLING`, `MAIL_FROM_NOREPLY`. Any role can be sent through another provider later by adding `MAIL_<ROLE>_HOST / _PORT / _LOGIN / _KEY` and running `ops/mail.py apply` again: no code change. The backend reads the file inside its container; no value is ever printed or passed as an argument.

```
ops/mail.py apply                              # give every active tenant site and the console its three Email Accounts
ops/mail.py test <to> [alerts|billing|noreply] [<site>]    # send one test message (default role noreply, default site the first tenant)
```

**The three sender roles:**
| Role | Address (default) | Used for | Shown as |
|---|---|---|---|
| alerts | `alerts@flexsourceltd.com` | platform alerts: licence, break-glass, payments that need a look | "ESTAVO Alerts" |
| billing | `billing@flexsourceltd.com` | credit and billing: top-up requests, unit notices, statements, invoices | "Flexsource Billing" |
| noreply | `noreply@flexsourceltd.com` | everything else, residents and renters included (the site's default sender) | "<Estate name> via ESTAVO" |

**Reply-To:** mail to residents and renters carries Reply-To the **estate's office e-mail** (Estate Settings, *Estate office email*; B2), so a reply reaches people, not the noreply box. If an estate has no office e-mail set, replies go to the platform support address (`estavo_support_email` in the site config, else a placeholder `support@flexsourceltd.com`) and a warning is logged: **set the office e-mail for every estate at onboarding.** A message already sent under a person's name (a staff reply from the desk) keeps it.

**The footer and the sender name** are the estate's own settings: *Email footer* (the last line of every e-mail) and *Email sender name* (blank: the estate name) in Estate Settings (B2).

**What you should see:** `ops/mail.py test you@example.com billing` delivers one message from "Flexsource Billing". **If it goes wrong:** an authentication error means the app password or the relay's allowed senders in Google Workspace; check `smtp.env` names (not values) with `ops/mail.py` help (A12).

## Testing deliverability (header check)
_Status: **Live**_

Send a test to a mailbox you control (`ops/mail.py test <to> noreply`), open it, and view the **original message headers**. Check three things: `Received-SPF: pass`, `dkim=pass` and `dmarc=pass` for the sending domain, and that `From:` shows the role's name and address while `Reply-To:` is the estate's office address. If any fails, fix the SPF/DKIM/DMARC records of the sending domain in Cloudflare DNS (Google Workspace's admin console shows the records to publish) and test again before any estate sends real notices. Do this once per sending domain, and again after any DNS change.

## WhatsApp per tenant: secrets, `ops/tenant.py whatsapp`, webhook, templates
_Status: **Built, off by default**; the messaging pages and the `ops/tenant.py whatsapp` command are **Coming** until the WhatsApp phase (2) is merged and the Meta app secret is installed_

WhatsApp is written but not yet merged to `main`, and every send is off while *Automatic notifications enabled* is off (Flexsource switches it on at go-live, once the estate's data has been checked: B2). What is already decided: each tenant has its own sender number and phone-number ID in Estate Settings (set by Flexsource, visible to the client); the Meta app secret lives in `~/estavo-stack/secrets/hooks/whatsapp_app_secret` (mode 600); Meta's webhook points to `https://hooks.flexsourceltd.com/whatsapp/webhook`; and messages go out only as approved **templates**, whose names are Estate Settings fields set by Flexsource. The template set (`docs/whatsapp-templates.md`) is reviewed by Gabriel before anything is submitted to Meta. A resident receives a non-reply message only after opting in. Nothing here can be exercised until the secrets are in.

## Hold-mode rules for notices
_Status: **Live**_

While a tenant's **licence is on hold** (A3), **no notice goes out**: e-mail is muted and new Email Queue rows are marked not sent, and WhatsApp refuses every send in its guard. **One exception:** the payment receipt to the resident is still sent. An **empty credit** pauses staff tools only; it does not stop resident notices. The Master is never held, and the gate and payment webhooks keep working in both cases.
