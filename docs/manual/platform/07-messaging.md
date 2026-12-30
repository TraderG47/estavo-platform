# A7 · Messaging: e-mail and WhatsApp

Applies to: main, 31 Dec 2026  ·  Status: DRAFT for review (batch 4)

## Email: Google Workspace setup, the three sender roles, display names, Reply-To rules, the footer setting
_Status: **Live**_

**One credentials file** drives all outgoing e-mail. The three addresses below are **"Send mail as" aliases** of the one Workspace user, set up in that user's Gmail settings: without the aliases Google rewrites the From address to the user's own. The file is `~/estavo-stack/secrets/sites/smtp.env` (mode 600; create it by hand with `umask 077` and `nano`, never paste it into chat). It holds `SMTP_HOST` (**`smtp.gmail.com`**, Google Workspace's own server, not the `smtp-relay` service), `SMTP_PORT` (587, STARTTLS), `SMTP_LOGIN` (the Workspace user), `SMTP_KEY` (an app password for that user) and the three from-addresses `MAIL_FROM_ALERTS`, `MAIL_FROM_BILLING`, `MAIL_FROM_NOREPLY`. Any role can be sent through another provider later by adding `MAIL_<ROLE>_HOST / _PORT / _LOGIN / _KEY` and running `ops/mail.py apply` again: no code change. The backend reads the file inside its container; no value is ever printed or passed as an argument.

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

**Reply-To:** mail to residents and renters carries Reply-To the **estate's office e-mail** (Estate Settings, *Estate office email*; B2), so a reply reaches people, not the noreply box. If an estate has no office e-mail set, replies go to the platform support address (`estavo_support_email` in the site config, else the platform's support address, `support@flexsourceltd.com`) and a warning is logged: **set the office e-mail for every estate at onboarding.** A message already sent under a person's name (a staff reply from the desk) keeps it.

**The footer and the sender name** are the estate's own settings: *Email footer* (the last line of every e-mail) and *Email sender name* (blank: the estate name) in Estate Settings (B2).

**What you should see:** `ops/mail.py test you@example.com billing` delivers one message from "Flexsource Billing". **If it goes wrong:** an authentication error means the app password is wrong or has been revoked (make a new one under Google Account → Security → App passwords) or the user has no 2-step verification; a message that arrives with the wrong From address means the alias is missing under "Send mail as"; check the `smtp.env` names (not values) against `ops/mail.py --help` (A12).

## Testing deliverability (header check)
_Status: **Live**_

Send a test to a mailbox you control (`ops/mail.py test <to> noreply`), open it, and view the **original message headers**. Check three things: `Received-SPF: pass`, `dkim=pass` and `dmarc=pass` for the sending domain, and that `From:` shows the role's name and address while `Reply-To:` is the estate's office address. If any fails, fix the SPF/DKIM/DMARC records of the sending domain in Cloudflare DNS (Google Workspace's admin console shows the records to publish) and test again before any estate sends real notices. Do this once per sending domain, and again after any DNS change.

## WhatsApp per tenant: secrets, `ops/tenant.py whatsapp`, webhook, templates
_Status: **Built, off by default** (merged 26 Dec). Nothing is sent until the Meta app secret is installed, a number is assigned to the tenant, the templates are approved by Meta, and Flexsource switches `notifications_enabled` on at go-live_

**One number belongs to one tenant, platform-wide.** The number's `phone_number_id` and its phone number are each unique across every tenant file, whatever the WhatsApp Business Account (WABA) it sits on. A tenant with no number is **email-only**: nothing is sent by WhatsApp and every notice goes by e-mail. Numbers change hands only through three commands, which write who, when and why into the tenant files (`whatsapp_log`) and keep given-up numbers in `ops/platform.yaml` (`whatsapp_released`). Commit both afterwards.

```
ops/tenant.py whatsapp-assign <tenant> --phone-number-id ID --phone-number +234... --waba flexsource|estate [--waba-id W]
        [--test-number | --staging-real-number --note N] --requested-by WHO --reason WHY [--confirm]
ops/tenant.py whatsapp-release <tenant> --requested-by WHO --reason WHY
ops/tenant.py whatsapp-transfer <from> <to> --requested-by WHO --reason WHY
ops/tenant.py whatsapp <tenant> [--token-file F] [--rotate-verify]      # the number's credentials, never printed
```
- `--confirm` is needed to give a tenant a number that another tenant released, so a new estate never writes to an old estate's residents by mistake.
- **`ops/tenant.py whatsapp <tenant>`** asks for the tenant's access token (or reads it from `--token-file`), keeps a verify token of the tenant's own, and installs both with the **Meta app secret** in the site's configuration, where estate users cannot see or change them. **Before the first run** put the Meta app secret in `~/estavo-stack/secrets/hooks/whatsapp_app_secret` (mode 600, created by hand as in A11).
- **Webhook:** point Meta's callback to `https://hooks.flexsourceltd.com/whatsapp/webhook`. estavo-hooks reads each event, finds which tenant's number it belongs to and forwards it signed to that site only; an event for a number two tenants claim is routed to nobody (`status` in the hooks CLI lists the conflicts) until you fix it.
- **Templates:** messages go out only as approved templates, whose names are Estate Settings fields set by Flexsource (B2, appendix). The generic `estavo_*` set is in `docs/whatsapp-template-set.md`; Gabriel reviews it before anything is submitted to Meta (Q12).
- A resident receives a non-reply message only after opting in.

**If it goes wrong:** a site that receives no WhatsApp events has no `whatsapp_phone_number_id` or the wrong one (check the registry, then `ops/provision_tenant.sh <tenant>`); a message that is not sent usually has no template name set for that message (Estate Settings shows the list).

## Notices during the pause
_Status: **Live**_

A lapsed licence and an empty credit are **one pause** (A3): the estate's staff tools stop, and **nothing a resident does**. Resident notices therefore **carry on** in both cases: invoices, reminders, receipts and check-in notices still go out by e-mail and WhatsApp, as the estate has them set. The Master is never paused, and the gate and payment webhooks keep working.

## WhatsApp numbers from the console
_Status: **Live**_

Console > Actions > **WhatsApp number: assign / release / move**. Give Meta's phone number id, the number with its country code and whose WABA it belongs to; say why. A number another client released is assigned only with the *reassign* kind. A number that still belongs to a client cannot be given to another. The rental messages are held by the client's *automatic notifications* switch like every other automatic message, and the rental WhatsApp templates are not yet approved, so rentals send e-mail only.
