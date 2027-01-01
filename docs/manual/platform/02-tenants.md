# A2 · Tenants

Applies to: main, 31 Dec 2026  ·  Status: DRAFT for review (batch 4)

The complete end-to-end procedure, with every command, is **`docs/onboarding-new-client.md`** (run once on a throwaway tenant on 25 Dec 2026; its section 12 lists what the run found). This chapter explains the parts and the other lifecycle actions.

## Tenant lifecycle at a glance
_Status: **Live**_

registry file → `ops/provision_tenant.sh` → licence → first accounts → domain (Cloudflare, NPM, extra domains) → Paystack subaccount → licence credit prepayment → data import → go-live checklist. Later: suspend or resume (registry `status`), backups (A8), deprovision.

## The registry file
_Status: **Live**_

One file per tenant, `ops/tenants/<id>.yaml`, committed to git. **No secrets, ever** (the schema refuses keys such as `token` or `password`). Every key the schema allows:

| Key | Required | Meaning |
|---|---|---|
| `id` | yes | Lowercase letters, digits, hyphens. Names the file |
| `display_name` | yes | The client's name |
| `short_code` | yes | Payment prefix, 3–4 capitals, unique; locked once the client has paid (`prefix_locked`) |
| `tenant_type` | yes | `estate` or `rental` |
| `bench` | yes | The bench host that runs it (`billing-main`) |
| `site_name` | yes | The primary domain and the site's name |
| `extra_domains` | no | More names for the same site |
| `status` | yes | `active` or `suspended` (suspended = maintenance mode) |
| `staging` | no | `true` for demo and test tenants: licensed automatically, no approval record |
| `notes`, `prefix_locked` | no | Free text; set by `ops/tenant.py lock-prefixes` |
| `company` | no | `name`, and `country`, `currency`, `time_zone` (default Nigeria, NGN, Africa/Lagos) |
| `whatsapp` | no | `phone_number_id`, `waba_id`, `waba`, `test_number`, `staging_real_number`, `note` |
| `payments` | no | `provider` (paystack), `environment` (test or live), `allow_no_subaccount` (staging only), `environment_log` |
| `backup` | no | `r2_prefix` |
| `billing_approval` | before a plan licence | `approver`, `date`, `document` |
| `licences`, `licence_auto_renew` | no | Written by `ops/license.py` (never edit); the auto-renew switch is Gabriel's, per client |

Template: see section 1 of the onboarding document. `python3 ops/registry.py validate` checks every file and refuses to work from an invalid registry, so a duplicate short code or domain never reaches routing.

## Provisioning
_Status: **Live**_

`ops/provision_tenant.sh <id> --migrate` (safe to repeat; it never deletes). It creates the site with ERPNext and the ESTAVO app, runs the setup wizard headlessly, sets the host name and maintenance mode, licenses a staging tenant, loads demo data for staging only, registers the client on the console, regenerates the domain map and smoke-checks the site. Allow about 25 minutes the first time.

**After provisioning:** run `ops/stack.sh admin-hosts` and add the new client's line to the operator's hosts file (A1), so `<id>.admin.flexsource.internal` resolves on the admin machine.

## Domains
_Status: **Live**_

Cloudflare DNS (proxied) and the NPM proxy host are yours to click (section 5 of the onboarding document gives the exact values). An extra name goes under `extra_domains:` in the registry, then `python3 ops/registry.py validate && ops/stack.sh reload-map`. The admin name `<id>.admin.flexsource.internal` needs a new line in the operator's **hosts file** for each client: run `ops/stack.sh admin-hosts` and add the new line (a resolver line would cover every client, but the hosts file is the setup in use).

## Staff users, data import, welcome mail
_Status: **Live**_

`ops/tenant.py create-estate-president|create-estate-admin <id> --email … --name "…"`: the person gets an e-mail to set a password (that e-mail is the welcome message), sent as "<Estate> via ESTAVO". Everyone else is added by the estate's own Administrator. Units and residents: Frappe's Data Import with the CSV templates in `docs/templates/` in the order Block, Customer, Building, Contact, Unit, Unit Occupant (`docs/bulk-onboarding.md`); `bench --site <site> data-import --file … --doctype … --type Insert --mute-emails` runs one from the command line.

## Suspend, hold, resume
_Status: **Live**_

- **Suspend** (administrative): set `status: suspended` in the registry, commit, run `ops/provision_tenant.sh <id>`: the site goes into maintenance mode. **Resume:** set `status: active`, same command.
- **Hold** (licence): not a command; it follows from the licence (A3): an expired licence and its grace, or an unpaid credit. Paying or renewing lifts it.

## Practice sites for staff training
_Status: **Live** (built 1 Jan 2027; not yet used for a real client)_

`ops/tenant.py training-site <tenant>` makes **`<tenant>-training`**: a staging copy with the made-up residents of every staging tenant (never the client's own), the client's type and services (except the internet link), payments on Paystack test, no WhatsApp number, notifications off and e-mail muted on the site. It is written as a registry file with `training_of: <tenant>` (and `staging: true`, which the registry insists on), must be committed, and gets a demo licence. After it is made, and after every reset, `estate_ops.training.audit` checks that no resident contact has a deliverable address or a phone number and that notifications are off; the reference copy is taken only when that is clean. The nightly backup leaves practice sites out.

**Reset nightly:** cron runs `ops/tenant.py training-reset --all` at 03:40 from the cron checkout: each practice site is put in maintenance mode, its reference copy (`sites/<site>/private/golden/database.sql.gz`) is restored, it is migrated, the audit runs again, and maintenance mode is lifted even if something failed. **Removal:** `training-remove <tenant>-training --confirm <full site name>` refuses anything that is not a practice site and anything whose registry file is not in git; it drops the site with no backup, removes the file (commit the deletion) and keeps the site's admin password file under `secrets`. Run it only when training is finished.

## Deprovisioning
_Status: **Live (manual, never automatic)**_

Never by a script and never without Gabriel's OK. Order: take a final backup (`ops/backup.py run <id>`) and confirm it reached R2; export what the client needs; get Gabriel's written OK naming the client; then drop the site (`bench drop-site`) and remove the registry file, the site's secret files and its OAuth client on the console. The hooks ledger is append-only: the client's ledger rows stay (they are the financial record).

**Backups and personal data (NDPA):** the client's backups in R2 (prefix `<id>/`) and any exports are kept only for the **retention period agreed in the contract**. When it ends, list and then delete that prefix from R2 by hand with the R2 configuration (A8), delete any exports and local copies of the client's backups (`~/estavo-stack/backups/<id>/`), and record the date and who did it in the registry notes. Personal data (residents' names, contacts, NINs) goes with the site and its backups; what stays is the ledger's financial rows (amounts, references, dates), which hold no more personal data than a payment reference.

## New client from the console (console v2)
_Status: **Coming**_

## New client from the console
_Status: **Live**_

**When to do this:** a client has signed and you are ready to make their site. **Who:** Gabriel. The rest of the onboarding (the accounts, the licence, the first invoice run) is in `docs/go-live-runbook.md`.

Console > Actions > **New client**: the client's id (lower-case letters, digits and hyphens), company name, a 3 or 4 letter payment prefix that starts like the company name, the type (estate or rental) and the site name (like `client.flexsourceltd.com`). It writes the client's registry file as a **real** client: active, **Paystack test**, **no WhatsApp number, no licence**. It never overwrites a file and refuses an id, site name or prefix already in use. Then it makes the site (several minutes; the screen follows the job).

**What it does not do:** it does not commit the registry file (the result tells you to), it does not issue a licence, and it does not put anything live. Those are separate steps you confirm yourself.

**What you should see:** the job ends `provisioned: true`. `ops/registry.py list` shows the client; open the site through **Open** in the console.
