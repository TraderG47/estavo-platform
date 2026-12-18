# ESTAVO multi-tenancy: one platform, many estates

Status: design, consolidated 18 Dec 2026. These are Gabriel's consolidated instructions of 18 Dec; they supersede earlier versions of this document.

**Scope.** `TraderG47/estavo-platform` is a multi-tenant platform for **new estates and rental businesses only**.
- It was forked from `estate_ops`. The two codebases stay separate permanently, and nothing is synced between them.
- Nothing from that origin is kept as tenant-specific code, fixtures, data, wording or branding: it is deleted, not relocated (section 7).
- There are no existing tenants and no grandfathering: every tenant follows the Master's grants from day one.

Goals:
1. permissions isolated per tenant;
2. tenants identified and routed by domain name;
3. WhatsApp and payments per tenant;
4. one generic release for everyone.

---

## 1. The model: one Frappe site per tenant

ESTAVO runs as **one bench (one image, one set of containers) with one Frappe site per tenant**. Frappe resolves every request to a site by the **Host header** (or `X-Frappe-Site-Name`), matched to a folder under `sites/`. Each site has its **own database, files, users, roles, settings and secrets**.

| Requirement | How the model meets it |
|---|---|
| Permissions per tenant | Separate database and user table per site. A user, role or permission in one tenant does not exist in another. |
| Domain identification and routing | Each site is named after its primary domain; extra domains map to it in the frontend nginx (section 3). |
| WhatsApp per tenant | Credentials and number live in each site's settings; events are routed by number through estavo-hooks (sections 4, 5). |
| Payments per tenant | One shared Flexsource Paystack account, tenants told apart by reference prefix, through estavo-hooks (section 6). |
| Backups, restore, retention | Per site, with its own R2 prefix. Restoring one tenant never touches another. |

**Not chosen:** one ERPNext Company per tenant on a single site. It would need routing and isolation code throughout, and one permission mistake could expose one tenant's residents to another.

## 2. Tenant registry and provisioning

- **Registry**: `ops/tenants/<tenant>.yaml`, validated by `ops/registry.py`. It holds:
  - tenant id and display name;
  - short code, which is the payment reference prefix and company abbreviation (section 6);
  - tenant type (`estate` / `rental`);
  - site name (the primary domain) and extra domains;
  - status (active / suspended) and a staging flag;
  - company (name, country, currency, time zone);
  - WhatsApp phone_number_id and WABA id;
  - payment provider (`paystack` only);
  - R2 backup prefix;
  - and later the licence and entitlements history (sections 9, 8.3) and the first Estate Administrator (section 10).

  Uniqueness is enforced across all hosts for the short code, domains, WhatsApp number and backup prefix. Unknown keys and anything that looks like a credential are refused: **no secrets in the registry**. `ops/platform.yaml` reserves platform domains (`hooks.flexsourceltd.com`).
- **`ops/provision_tenant.sh <tenant>`** (idempotent):
  1. validates the registry;
  2. runs `bench new-site <primary-domain>` and installs `erpnext` and the ESTAVO app;
  3. sets a random Administrator password, stored only in `~/estavo-stack/secrets/sites/<site>.admin` (mode 600, never printed);
  4. runs the headless company setup from the registry (company, abbreviation = short code, country, currency, time zone) and creates Estate Settings;
  5. sets the host name and maintenance mode by status;
  6. regenerates the domain map and smoke-checks the site through the frontend.

  Later phases add the licence (1a), the first Estate Administrator (1b), backups (6) and seed data (7). The site's encryption key is recorded off-server by Gabriel.
- **Deprovisioning is never automatic.** Suspending a tenant is a registry change plus one command. Deleting a site needs a backup and Gabriel's explicit OK.
- **No shared users across sites.** The platform acts through ESTAVO Master (section 10).

## 3. Domains and routing

- **Site name = primary domain.** The frontend resolves the site per request from a generated `map $host $estavo_site` (`ops/registry.py site-map`). Site folders are never symlinked.
- **An unknown Host gets a plain 404**, never a default tenant. So do the bare IP and the platform's reserved domains on the tenant frontend.
- DNS for each tenant domain goes through Cloudflare to NPM on `webcontrol`, then to the ESTAVO frontend (`10.100.56.12:8042`). NPM has **one proxy host per tenant domain** (no catch-all), with WebSockets on and the Host header passed through unchanged.
- **Email:** each tenant domain has its own outgoing Email Account and SPF/DKIM.

## 4. Platform services (Docker, compose project `estavo`)

### 4.1 estavo-hooks
- **Public only through Cloudflare → NPM → `hooks.flexsourceltd.com`**, because Paystack and Meta call it from the internet.
  - Its public listener exposes **only the webhook paths**: Paystack, and Meta from phase 2. Everything else returns 404.
  - **Every signature is verified**: Paystack's HMAC-SHA512 with the secret key, and Meta's `X-Hub-Signature-256` with the app secret.
  - The public listener is published on `10.100.56.12` at a free port chosen with `ss -tlnp` when it is built. It is the NPM target for `hooks.flexsourceltd.com` only.
- **Internal API**: start, verify and refund payments, and routing by prefix and by WhatsApp number.
  - It is reachable **only on the `estavo` Docker network, with no published port**.
  - Each site authenticates with its own credential.
  - The service refuses a reference outside the calling site's prefix, and refuses new sessions for a tenant past its licence payment cut-off (9.2).
- **It alone holds the Paystack secret key**, mounted from `~/estavo-stack/secrets/hooks/` into this container only. Sites never hold it.
- **Forwarding**: a verified event is stored raw, then forwarded to the tenant's site over the internal network (the frontend, with the site's Host) as a request signed by estavo-hooks. An event for an unknown prefix or number is kept and reported, never dropped.

### 4.2 estavo-master
- The **Master console**, reachable **only through Twingate**: no public DNS record and no NPM host.
- Until it is built, ESTAVO Master works through ops commands on the server (section 10).

## 5. WhatsApp per tenant

- **Per-site settings** (WhatsApp section of Estate Settings, secrets as Password fields): phone_number_id, WABA id, access token, webhook verify token, sender display name. Nothing about WhatsApp is site-wide or hard-coded.
- **Routing**: the Meta app's callback is estavo-hooks (`hooks.flexsourceltd.com`).
  - `messages`-type changes are routed by `metadata.phone_number_id`, using the registry.
  - WABA-level events (template status and category, quality, account alerts) carry no phone_number_id. They are routed by WABA id or handled at platform level for the shared generic templates.
  - A POST holding several `entry`/`changes` is split per tenant.
  - The raw body is forwarded byte for byte with its signature header.
- **Each site filters per change**: changes for numbers that aren't its own are logged and skipped, and 200 is returned.
- **Templates**: a generic set (`estavo_number_confirmation`, `estavo_invoice_issued`, …) with the estate's name as a parameter, never at the start or end of the body. Each site maps template keys to names in its own settings. Rental tenants get rental templates (rent invoice, rent due, tenancy renewal).
- **Cost per tenant**: WhatsApp is billed per message per number. Each site's WhatsApp Status Event log gives its volume.
- **Rental tenant at launch: email only** (decision 4). Phase 2 comes after go-live unless the client needs it earlier.

## 6. Payments: one shared Paystack account

**The platform is Paystack-only.** Every tenant is on **one Flexsource Paystack account**. All Squad-only code (the Squad adapter, webhook, the temporary transfer-account pool, its commands, jobs, settings and docs) is deleted in phase 3.

**Reference prefixes** tell tenants apart. They are enforced by the registry, and each is the tenant's `short_code` and ERPNext company abbreviation:
- **Format**: exactly 3–4 uppercase letters and a hyphen (`DEM-…`). Matching is exact up to the hyphen: `DEM-` never matches `DEMO-`.
- **Unique** per tenant across all hosts.
- **Related to the estate company**: the first letter is the company name's first letter, and every letter appears in order in the company name (DEM: Demo Estate; RNT: Rent Portal).
- **Permanent once the tenant has received a payment**: the registry marks the tenant `prefix_locked: true`. From then on the validator refuses changing the prefix, removing the lock or deleting the tenant, checked against the committed registry.

**Flow**:
- A site asks estavo-hooks' internal API to start a session, verify a payment or refund one.
- Paystack's webhook reaches estavo-hooks, which verifies it and forwards it to the site by prefix.
- **Every site still rejects a foreign prefix** (logged, 200 returned).

**Interim settlement**, until a gateway that pays Flexsource and the estate at once is found (phase 3a):
- Payments land in Flexsource's account.
- The estate's site records each payment immediately, against **"Due from Flexsource (clearing)"**, an asset account, not the bank.
- A **payout entry** moves the amount to the estate's bank when Flexsource pays out. It records the bank reference and date and is made by ESTAVO Master.
- A per-estate **settlement report** shows collected, fees (gateway fees and any platform fee), payouts, and the balance still due from Flexsource. The platform digest lists each estate's balance.

## 7. A generic release

**The release is generic; an estate's identity comes only from its own site.** Customer-facing pages come first.
- **Deleted, not relocated**: everything specific to the estate the code was forked from (code, fixtures, records, wording, branding, template names, hard-coded domain, support addresses, phone number).
- **Shared assets carry no tenant**: nothing tenant-specific in `public/`, bundled JS/CSS, templates or images. Every site serves the same `/assets`. Anything that names the estate is rendered per request from the site: the web app manifest moves from `/assets/.../manifest.json` to a per-site route, and links are built from the site's own URL.
- **Per-site branding in Estate Settings**:
  - estate name, logo and favicon (files uploaded on the site, not image files in the app);
  - colours, portal title and login-page text;
  - email sender and footer;
  - manifest name, page title and meta description;
  - the estate's WhatsApp number shown to people.
- **A new tenant gets a neutral ESTAVO default** that shows its own name (the Company name).
- **Fixtures** keep only generic roles, permissions, workspaces and print formats.
- **Surfaces**: sign-in, sign-up, password reset, the portal, pay pages and pay links, the gate key page and other guest pages, 404 and error pages, print formats, emails, WhatsApp templates and free-text messages.
- **CI**: this repo publishes only to `ghcr.io/traderg47/estavo-platform` (phase 0).

**Acceptance test**: a fresh site provisioned from the registry contains no occurrence of "Kingsbay", "KBE" or "Willcrown" in its UI, messages, documents or settings. The test also fetches the rendered sign-in, password-reset, portal and guest pages (pay link, issue link, notice link, gate) and **every file under `/assets`** through the site's own Host, and fails on any of the three words.

## 8. Tenant types, modules and services

- `tenant_type` = **estate** (units, occupants, access codes, gate, levies, move-in/out) or **rental** (rent billing: properties, tenancies, rent periods, deposits, service charge, renewals; specified separately).
- Rent billing is a module of the same ESTAVO app, not a fork, so fixes reach every tenant.
- Shared by every type: the billing engine, payments, WhatsApp and email notices, portal login, announcements, logs and retention.

### 8.1 Services & modules switches (Estate Settings, per site)

Estate Settings gets a **Services & modules** section. The tenant type sets the defaults at provisioning. An Estate Administrator (section 10) can switch a service on or off afterwards, **but only among the services the tenant is entitled to** (8.3). An unentitled service is not shown at all.

**A switch that is off is off everywhere:**
- **hidden** in desk (workspaces, sidebar, number cards, reports, list views) and in the portal (pages, menu items, home screen, pay options, issue categories);
- **not charged**: billing raises no line or invoice for it, and leaves it out of monthly totals, "covers you to", pay-ahead and reminders;
- **no notices**: no WhatsApp, email or digest about it, and WhatsApp commands for it answer as unknown;
- **endpoints and jobs stop**: its whitelisted and guest endpoints refuse with a plain error (for example the gate key endpoint), and its scheduled jobs return at once;
- **switching off keeps the data**: nothing is deleted or cancelled, and switching back on resumes from the next run, with no back-billing.

One function, `service_enabled(company, code)`, answers every check: entitled (8.3) **and** switched on.

| Code name | What it covers | Default: estate | Default: rental |
|---|---|---|---|
| `access_codes` | Access codes, gate page and guard keys, gate sessions and exit checks, QR, check-in notices, access holds, the Access Code Service charge, the CODE/CODES/CODES REPORT commands, gate reports | on | off |
| `garbage_collection` | The pass-through waste fee (8.2) | on | off |
| `levies` | Levy Runs | on | on |
| `fines` | Infractions and fines | on | off |
| `move_out` and `ownership_change` | The move-out and change-of-ownership workflows | on | off |
| `short_let` | Short-let units | on | off |

Later switches are **recurring services** of the same kind as garbage collection. Each has a code name, a display label, an Item, an income or pass-through account, its own invoice or a share of the monthly one, and a flag for whether it counts toward suspension. They are configuration of one generic model, not new code for each:
- `service_charge`: estates and rentals, on by default for rental;
- `security_levy`: a recurring monthly security charge;
- `power` and `water`: flat-rate monthly. Metered billing is a separate module.

**Turning `access_codes` off on a site that has active codes** needs a confirmation that names how many are active. They are then expired: kept, with status Expired and the reason recorded.

**Phase 5r**, before the rental go-live: rental defaults, with access codes, gates, fines and move-out hidden for rental tenants.

### 8.2 Garbage collection

The LAWMA-specific service becomes the generic service `garbage_collection`, with a per-site **display label** (default "Garbage collection fee"). Every user-facing text uses the label: invoices, the pay page ("Pay {label} only"), WhatsApp and email wording, reports, workspace cards and the issue category.
- The Item is `{label}` and the liability account `{label} Payable`, built per site and never hard-coded with a company abbreviation.
- The defaulter list becomes a generic `Service Defaulter` (with a `service` field).
- The reports become "{label} defaulters" and "Income excluding pass-through services".
- The WhatsApp template is `estavo_service_reminder`, with the label as a parameter.
- There is no data to carry over, so the names are simply changed.

### 8.3 Features and entitlements (rule for every feature)

- **One release for everyone, off by default.** New features ship to every tenant in the same release, disabled. Each feature is declared once in code (`features.py`): a key, a description, and the release it came in.
- **Only ESTAVO Master grants or withdraws a feature or service for a tenant** (`ops/features.py grant|revoke <tenant> <key>`, later the Master console).
  - The result is a signed **entitlements** document: the same signing, storage in `site_config.json` and verification as the licence (9.1).
  - Every change is logged in the registry (`entitlements:` history).
  - A missing or invalid document grants nothing beyond the tenant type's base set, and Flexsource is alerted.
- **There is no grandfathering**: there are no existing tenants. At provisioning, the tenant type's base set is granted explicitly, and anything else is granted by the Master.
- **Disabled means absent**: hidden in desk, portal and menus, scheduled jobs and notices off, endpoints refusing. Migrations still run on every site, so the schema is the same everywhere. One check, `feature_enabled(key)`, backs every guard.
- **Granting** may run a one-off setup for that site (an idempotent `on_enable` hook). **Revoking keeps the data.**
- **Bug and security fixes are never flagged.**
- **Two layers**:
  - the Master sets **entitlements**, meaning what a tenant may use;
  - within those, the Estate Administrator switches **entitled services** on and off for day-to-day operation (8.1);
  - features that are not services have no estate switch: granted means on.
- Tenants see their grants read-only on the Subscription page (section 10).
- **Tests**:
  - a new feature is off on every site after the release;
  - an Estate Administrator cannot enable it through desk, the REST API or a database edit;
  - granting makes it work on that site only;
  - revoking then granting again keeps its data;
  - an estate switch cannot turn on an ungranted service;
  - a forged entitlements document is rejected.

## 9. Licensing and subscription

Every tenant runs under exactly one of two methods, set only by ESTAVO Master. The method and its terms are in a **signed licence**. Estate Administrators see it read-only on the Subscription page (section 10) and cannot change it. Switching methods is a new licence with an effective date.

### 9.1 The signed licence

- **Issued by** `ops/license.py` (later the Master console). For example: `issue <tenant> --method company --mode term --years 2 --grace-weeks 2`, `issue <tenant> --method company --mode demo --months 1`, `renew <tenant> --years 1`, `show <tenant>`. It refuses a tenant that is not in the registry.
- **Contents**:
  - tenant id, site name and short code, so a licence cannot be copied to another site;
  - serial number, method, mode, start and expiry (none for perpetual and for resident-paid);
  - grace in whole weeks;
  - the fee terms for resident-paid;
  - issue time, issuer and the signing key id.
- **Signature**: Ed25519 (the `cryptography` package in the image).
  - The private key is kept off every site: on the ops host at `~/.config/estavo/licence/` (mode 600), outside `~/estavo-stack` and every container mount, never in git. Later it moves to estavo-master.
  - Gabriel keeps an offline backup.
  - The public keys (by key id, to allow rotation) ship in the release.
- **Stored** in the site's `site_config.json`, not in the database. An edited or copied licence fails the signature or the site check.
- **Verified** on every request, cached per site for a few minutes and cleared when a licence is issued.
- **A missing, forged, edited or foreign licence** alerts Flexsource at once and **starts the grace period**; it does not go straight to hold.
  - The moment it was first seen is recorded in `site_config.json`, so grace can't be restarted.
  - Grace lasts as long as the last valid licence allowed, or 1 week when there never was one.
  - From that moment the site is treated as past expiry, and a valid licence ends it at once.
- **Every issue or renewal is logged in the registry** (`licences:` in `ops/tenants/<id>.yaml`: serial, method, mode, start, expiry, grace, fee terms, issued at, issuer, SHA-256 of the licence). It is committed to git.
- `provision_tenant.sh` refuses to finish a site without a licence; staging sites get a demo licence.

### 9.2 Method 1: company-paid licence

- **Modes**:
  - demo: 1, 2 or 3 months, full features, with a permanent "Demo until <date>" banner in desk;
  - term: 1 to 5 whole years;
  - perpetual: never expires, and none of the dates below apply.

  Demo to term keeps the same site and data.
- **Grace**: per licence, in whole weeks, from 1 to 4.
- **Timeline** (E = expiry, G = grace):

| When | What happens |
|---|---|
| E − 30, 14, 7 and 1 days | A notice to the tenant's Estate Administrators (email, and WhatsApp through a generic platform template), a desk banner from E − 30, a line in the platform digest |
| E − 7 days | **Payment cut-off**: no new payment sessions (the site and estavo-hooks both refuse them). Pay links and pay pages say online payment is unavailable. Webhooks are still recorded for sessions started before the cut-off. |
| E to E + G | Grace: warnings only; everything else works except online payment |
| After E + G | **Hold**, until a new licence is issued |

- **Hold**:
  - **Desk users**, Estate Administrators included, see the fixed platform text "ESTAVO licence expired. Contact Flexsource for ESTAVO renewal."
  - **Residents on the portal and guest pages** see "This service is temporarily unavailable. Please contact your estate management."
  - Both texts are platform-level: not settings, not translatable and not overridable by branding.
  - Whitelisted and guest endpoints and the realtime connection refuse.
  - **Invoices keep being raised silently**, with no notices.
  - Every other scheduled job and all notices stop: WhatsApp, email and the email queue.
  - ESTAVO Master is not held. It records cash and transfer payments during hold (section 10).
  - **Exceptions**:
    - payment webhooks are verified and recorded with no notices, so no money goes unrecorded;
    - the gate falls back to **manual verification**: codes are not validated, and each entry is logged as manual.
  - All data is kept. A new licence restores everything at once.
- **Renewal** is manual, by ESTAVO Master only.
- **Data export after expiry** is done by ESTAVO Master only, as a paid service. There is never self-service export.
- **Platform digest**: a daily job on the ops host reads every tenant's licence state. It sends Flexsource one line per tenant within 30 days of expiry, in cut-off, in grace or on hold, plus each estate's settlement balance (section 6).

### 9.3 Method 2: resident-paid (Technology Service Fee): parked

**Phase 3a is parked** while Gabriel looks for a gateway that pays Flexsource and the estate at once, and checks the merchant-of-record question. Until then every tenant is company-paid, on the shared account with interim settlement (section 6). The design as recorded:
- ESTAVO is always on for the estate. The licence has no expiry, but the platform can still suspend a tenant through the registry.
- **Invoice line** "Technology Service Fee" on every invoice for estate services:
  - a percentage of the estate contribution or a fixed sum per invoice, set in the signed licence;
  - whether a charge counts toward the percentage is set per charge, and pass-through charges are excluded by default.
- **Split at collection** (if Paystack is kept): Flexsource's integration is the main account, and the estate is a subaccount.
  - Each transaction carries `subaccount`, `transaction_charge` = the fee settled by this payment plus the payer's gateway surcharge, and `bearer=account`.
  - A payment that settles only fee goes without a subaccount.
- **Accounting, both legs**: the fee credits "Technology Service Fee Payable – Flexsource", and a split payment clears it.
- **Payments outside the gateway**: the fee is owed by the estate to Flexsource, on a monthly statement.
- **Part-payments**: the fee is settled first, tracked per invoice.
- **Unpaid fee**: a fee still outstanding N days after its invoice's due date (configurable, default 14). The resident then loses portal self-service and notices, but not access codes.
- **Refunds** reverse both legs in ESTAVO's books.
- **Paystack facts to confirm** (from Paystack's public OpenAPI spec; its docs refused automated reads):
  - a subaccount is a bank account under the main integration, so Flexsource is merchant of record;
  - one webhook URL per integration, which is now handled by estavo-hooks;
  - the refund call takes one amount with no per-leg control;
  - `transaction_charge` is a flat amount per transaction.

### 9.4 Tests

- **Licence:**
  - demo expiry;
  - term expiry: cut-off at E − 7, grace, then hold, with each grace length from 1 to 4 weeks;
  - perpetual never expires;
  - a forged, edited, missing or copied licence alerts Flexsource and starts grace;
  - an Estate Administrator cannot change the licence through desk, the REST API or a database edit;
  - an Estate Administrator is locked out during hold;
  - a payment recorded by the Master during hold is posted;
  - renewal restores service;
  - a webhook for a session started before the cut-off is recorded during grace and hold, with no notice;
  - no new session after the cut-off, at the site and at estavo-hooks;
  - the gate answers "manual verification" on hold;
  - the hold texts are exact and the same on every site;
  - warnings go out at 30, 14, 7 and 1 days, once each.

## 10. Accounts and roles

- **ESTAVO Master**: the full superuser ("god" profile).
  - **Rights**: on every tenant it has System Manager and Administrator-equivalent rights, plus licence, subscription, feature, payment, payout and export control.
  - **Impersonation**: it can **impersonate any user** (Estate Administrator or occupant) with Frappe's own impersonation (a role holding the `impersonate` permission on User). Frappe records it in the Activity Log and in document versions (`impersonated_by`).
  - **Logging**: every Master action and impersonation is logged on the site, in a read-only Master Action Log that tenants cannot edit or delete, and centrally (on the ops host, later in estavo-master). Each entry records the action, the target, the reason and the link id.
  - **Never through a tenant's login page.** It opens a tenant, or a specific user, from the Master console with a **one-time, short-lived signed link**:
    - Ed25519, with its own Master key, separate from the licence key;
    - the audience is the site;
    - it expires after about 60 seconds and is used once (nonce stored on the site);
    - an optional "as user" target, and a mandatory reason.
  - **The link opens a session** as the site's own Master user, a system user with no password, hidden from tenant user lists and out of the Estate Administrator's reach, then impersonates the target if one was given.
  - **Master credentials typed on a tenant domain fail like an unknown user.**
  - **Until estavo-master exists**: `ops/master.py open <tenant> [--as <user>] --reason "…"` mints the link on the server. Other actions are ops commands: `ops/license.py`, `ops/features.py`, and `ops/tenant.py record-payment | payout | export | create-estate-admin`.
- **Frappe's built-in Administrator** on each site:
  - Its password is random, stored only in `~/estavo-stack/secrets/sites/<site>.admin`, never printed.
  - **Login as Administrator is refused on tenant domains** (password, login link, reset, API keys), with the same response as an unknown user.
  - It works only from `bench console` / `bench execute` on the server.
  - So `ops/check_stack.sh` stops logging in as Administrator over HTTP. It uses a test Estate Administrator user, plus bench-side checks.
- **Estate Administrator**: the tenant's top role.
  - **Full estate operations**: units, residents, billing, payments, access, notices, reports, staff accounts.
  - **Not System Manager**: no System Settings, Role Permissions, Customize Form, Server or Client Scripts, or platform-level website and print settings.
  - **Creates staff only with roles up to its own**, enforced by a guard on user creation and role changes.
  - **Sees licence, subscription and granted features** read-only on the **Subscription page** (mode, expiry, grace or hold status, payment cut-off date, granted features and services), and switches only granted services on or off.
  - **The hold applies to it.**
  - Provisioning creates the **first Estate Administrator** (a `first_admin` email in the registry; the password is set by an emailed link).
  - No tenant user gets System Manager.
- **The code today** relies on System Manager in 108 places across 58 Python files. System Manager also has permissions on 35 of 52 DocTypes, on 19 reports, in 19 JavaScript checks and in the fixtures.
  - Each becomes "Estate Administrator" (or ESTAVO Master) through one helper and matching DocPerms.
  - ERPNext's DocTypes (Customer, Sales Invoice, Payment Entry, Journal Entry and the like) get Estate Administrator permissions through fixtures.
  - The User DocType gets a guarded Estate Administrator permission.
- **Tests**:
  - Administrator login is refused on tenant domains (password, login link, reset, API key), with the same response as an unknown user, and still works from bench;
  - Master credentials typed on a tenant domain fail like an unknown user;
  - a Master link works once, only before it expires and only on its own site;
  - impersonation by the Master is logged on the site and centrally;
  - an Estate Administrator cannot reach System Settings, Role Permissions, Customize Form or Server Scripts, and cannot grant a role above its own;
  - an Estate Administrator cannot change the licence or features, and is locked out during hold;
  - a scripted walk-through of the main desk pages as an Estate Administrator succeeds;
  - provisioning creates exactly one first Estate Administrator.

## 11. Operations

- **Releases**: one image for all tenants. Migrate **site by site**: maintenance mode on, pre-migrate backup, `bench --site <site> migrate`, smoke check, maintenance off, next site. A failure stops the rollout, and the failed site's backup is the rollback point.
- **Backups**: per site (`bench --site <site> backup --with-files`, including `site_config.json`) to `r2:<bucket>/<tenant>/…`, encrypted. Each site's encryption key is also recorded off-server. They run for every active tenant site.
- **Restore test** per tenant before that tenant goes live.
- **Monitoring and digests**: failed-send digest, error digest and retention per site, to that tenant's Estate Administrators and to Flexsource. The platform digest is described in 9.2.
- **Capacity**: measure RAM and database size per site. Workers and queues are shared, so watch queue depth per site.

## 12. Environments and repositories

- **billing-main (10.100.56.12)** is the ESTAVO host for development, staging and the first tenants. It also runs other production services that the ESTAVO work never touches.
- **Repository**: `estavo-platform`, with work on `feature/*` branches; Gabriel merges to `main`. There is no syncing with `estate_ops`.
- **Image**: built locally on billing-main (`ops/build_image.sh`) as `estavo-platform:<tag>`, on Frappe v16.67.0 and ERPNext v16.64.0 with pinned Python dependencies (`ci/constraints.txt`, regenerated with `ci/resolve_constraints.sh`).
- **Staging tenants**: `demo-estate.flexsourceltd.com` (DEM, seeded test data only, no real residents) and `rent-portal.flexsourceltd.com` (RNT, rental).

## 13. Decisions

Decided on 18 Dec:
- **Registry**: `ops/` in this repo.
- **Domains**:
  - rental tenant `rent-portal.flexsourceltd.com` (RNT);
  - demo estate `demo-estate.flexsourceltd.com` (DEM);
  - platform webhooks on `hooks.flexsourceltd.com`.
- **Payments**:
  - one shared Flexsource **Paystack** account;
  - prefixes as in section 6;
  - interim settlement through clearing and payouts;
  - the key only in estavo-hooks.
- **Licensing (section 9)**:
  - a missing or invalid licence alerts Flexsource and starts grace;
  - hold invoices silently;
  - the Master records payments during hold;
  - the fee basis is per charge, with pass-through charges excluded;
  - a fee is unpaid after N days (default 14);
  - phase 3a is parked, pending the merchant-of-record check.
- **Accounts**: the ESTAVO Master, Administrator and Estate Administrator model of section 10.
- **Rental go-live**: rental defaults (5r) first; email-only at launch.

Open:
1. **Generic template wording** (section 5): approve the template set before it is submitted to Meta.
2. **Unit suspension without access codes** (8.1): what a suspension withdraws on a site where access codes are off.
3. **Impersonation notices** (section 10): Frappe tells the impersonated user, with an in-app alert and a "Security Alert" email that includes the reason. Keep that (transparent to residents) or suppress it for Master impersonation, which is still logged?
4. **Rental tenant's WhatsApp** (section 5): whether phase 2 must come before go-live; Gabriel confirms with the client.
5. **estavo-master's address for Twingate** (4.2): the console must be reachable through the Twingate connector only. Gabriel chooses the address it listens on: a port on `10.100.56.12` defined as a Twingate resource is also reachable from the LAN unless the host firewall restricts it, and the firewall is outside this work.
6. **Merchant of record** for phase 3a (9.3).

## 14. Phases and estimates

Working days of build and test. Each phase is reported before the next starts. **Order: 0 → 1 → 1a → 1b → 3 → 4 → 5r → 6 → 7 → rental go-live, then 2, 5 and 3a.**

| Order | # | Phase | Estimate |
|---|---|---|---|
| 1 | 0 | CI guard: publishes only to `ghcr.io/traderg47/estavo-platform` (done) | 0.5 d |
| 2 | 1 | Registry and provisioning: `ops/tenants/*.yaml` with checks (prefix rules), the `estavo` stack with routing by Host and a 404 for unknown hosts, `provision_tenant.sh`, the domain map, the two staging sites; Frappe v16.67.0 / ERPNext v16.64.0 and a click-through of desk and portal | 3–4 d |
| 3 | 1a | **Licensing** (9.1–9.2): signed licence and `ops/license.py`, registry log, verification, missing/invalid licence → alert and grace, demo banner and warnings, payment cut-off, grace of 1–4 weeks, hold with the platform texts and silent invoicing, record-only webhooks, gate manual verification, scheduler and notice guard, platform digest, tests (9.4) | 7–9 d |
| 4 | 1b | **Accounts and roles** (section 10): Estate Administrator across the code, DocTypes, reports, JS and fixtures, and on ERPNext DocTypes; guarded user creation; Administrator refused on tenant domains; the site's Master user and role, the signed one-time Master link (key, nonce, expiry, audience), impersonation and the Master Action Log, `ops/master.py` and `ops/tenant.py`; first Estate Administrator at provisioning; Subscription page; `check_stack.sh` without Administrator over HTTP; tests | 10–13 d |
| 5 | 3 | **Payments, Paystack only** (sections 4.1, 6): **estavo-hooks** (public webhook-only listener behind NPM, internal API on the Docker network only, the Paystack key, signature checks, forwarding by prefix, licence cut-off); sites calling estavo-hooks and rejecting foreign prefixes; prefix lock after the first payment; clearing account, payout entries and the settlement report; deleting all Squad code; tests | 8–10 d |
| 6 | 4 | **Generic release** (section 7), customer-facing first: delete everything specific to the forked estate; per-site branding and neutral ESTAVO defaults, per-site manifest, links from the site's URL, wording and WhatsApp number from settings; generic fixtures; the page and `/assets` scan | 6–8 d |
| 7 | 5r | **Rental defaults** (8.1): the `service_enabled` framework; for rental tenants, access codes, gates, fines and move-out hidden, endpoints refusing, jobs skipping; defaults at provisioning; tests | 5–7 d |
| 8 | 6 | Per-site backups and operations | 2–3 d |
| 9 | 7 | Staging tenants: seeded demo estate (no real residents) and the rental tenant | 1–2 d |
| 10 | 2 | WhatsApp per tenant (section 5) on estavo-hooks: per-site settings, routing by number and WABA, per-change filtering, `estavo_*` templates | 4–6 d |
| 11 | 5 | **The rest of the switches, features and entitlements** (8.1–8.3): signed entitlements and `ops/features.py`, feature declarations and guards, `on_enable` hooks, estate switches within entitlements, `access_codes` switchable on estates, `garbage_collection`, levies, fines, move-out, ownership change and short-let switches, recurring-service model, tests | 7–9 d |
| 12 | 3a | Technology Service Fee (9.3): **parked** | 13–17 d |
| — | 8 | estavo-master console (4.2): not yet scheduled; until then ops commands | about 6–8 d |

Total: about 67–89 working days with 3a, or 54–72 without it, plus the Master console.
- **Phase 4** is 6–8 d, down from 8–10: delete, don't relocate, and no seed that keeps an old look.
- **Phase 5** is 7–9 d, down from 9–12: no grandfathering, and garbage collection is a straight rename with no data to carry over.
- **Phase 1a** is 7–9 d, down from 8–10: no existing tenants to license before the release, and no other host.
- **Phase 1b** is 10–13 d, up from 9–12: the signed Master links, impersonation and the Master Action Log, with no migration of existing admins.
- **Phase 3** is 8–10 d, down from 8–11: Paystack only, and deleting the Squad code.

**When the rental tenant could go live**: after phase 7, about 40–53 working days from Monday 21 Dec 2026. That is **between 17 February and 8 March 2027**, counting Nigerian public holidays (25 and 28 Dec, 1 Jan) but no waiting between phases for review. It also needs:
- the DNS and NPM entries for the tenant domains and `hooks.flexsourceltd.com`;
- Flexsource's Paystack account, with test keys before phase 3 testing and live keys before go-live.
