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
| Payments per tenant | One shared Flexsource Paystack account; each estate is a Paystack subaccount paid directly at each payment; tenants told apart by reference prefix, through estavo-hooks (section 6). |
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
  - WhatsApp phone_number_id, WABA id, whose WABA it is (Flexsource's or the estate's) and, for staging, the test-number flag (section 5);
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
  - **Every signature is verified**: Paystack's `x-paystack-signature` (HMAC-SHA512 of the raw body with the secret key), and Meta's `X-Hub-Signature-256` with the app secret.
  - **Paystack webhooks are also limited to Paystack's webhook IPs**: `52.31.139.75`, `52.49.173.169`, `52.214.14.220`. Any other source gets the same 404.
    - The request reaches estavo-hooks through Cloudflare and NPM, so the client IP is read from the header NPM sets from Cloudflare's `CF-Connecting-IP`, and only on requests that come from NPM's own address.
    - That header can be trusted only if the origin accepts Cloudflare alone. If NPM can be reached directly from the internet, the header can be forged, and the signature is then the only real control (open decision 4).
  - The public listener is published on `10.100.56.12` at a free port chosen with `ss -tlnp` when it is built. It is the NPM target for `hooks.flexsourceltd.com` only.
- **Internal API**: start, verify and refund payments, and routing by prefix and by WhatsApp number.
  - It is reachable **only on the `estavo` Docker network, with no published port**.
  - Each site authenticates with its own credential.
  - The service refuses a reference outside the calling site's prefix, and refuses new sessions for a tenant past its licence payment cut-off (9.2).
- **It alone holds the Paystack secret key**, mounted from `~/estavo-stack/secrets/hooks/` into this container only. Sites never hold it.
  - **Paystack's secret-key IP whitelisting** is enabled for billing-main's public IP, so the key works only from this host's egress address. Gabriel sets this in the Paystack dashboard. If the egress IP changes, every Paystack call fails until the whitelist is updated; the hooks health check reports it.
- **Platform ledger**: estavo-hooks keeps its own small append-only store (a database volume of its own, not a tenant site). It records Flexsource's share and Paystack's fee for every payment, the subaccount and DVA map per tenant, and the raw events.
- **Forwarding**: a verified event is stored raw, then forwarded to the tenant's site over the internal network (the frontend, with the site's Host) as a request signed by estavo-hooks. An event for an unknown prefix or number is kept and reported, never dropped.

### 4.2 estavo-master
- The **Master console**, reachable **only through Twingate**: no public DNS record, no NPM host and **no published port** (decided 18 Dec).
- It sits on a **dedicated Docker network, `estavo_master`**, with a fixed container alias. Gabriel attaches the Twingate connector container to that network himself (`docker network connect`) and defines the Twingate resource on the container alias.
- estavo-master reaches the tenant sites and estavo-hooks' internal API over the `estavo` network.
- Until it is built, ESTAVO Master works through ops commands on the server (section 10).

## 5. WhatsApp per tenant

Decided 18 Dec (replaces the earlier WhatsApp design).

- **One number per estate.** Every estate has its own WhatsApp number, never shared with another estate.
  - **A number belongs to one tenant platform-wide** (Gabriel, 19 Dec): both its `phone_number_id` and the number itself (`phone_number`, E.164 such as `+2347070000939`, compared after normalising) are unique across every tenant file, on every host, whatever the WABA. Enforced by registry validation (and CI), by `ops/tenant.py whatsapp-assign` when the Master assigns a number, and at runtime by estavo-hooks, which routes a number two tenant files claim to nobody, logs an error and lists it in `status`.
  - Numbers change hands only through `ops/tenant.py whatsapp-assign | whatsapp-release | whatsapp-transfer <from> <to>` (each with `--requested-by` and `--reason`), which log who, when and why in the tenant files (`whatsapp_log`; a transfer in both). The registry refuses a number that left its tenant by a hand edit.
  - Released numbers are kept in `ops/platform.yaml` (`whatsapp_released`); assigning one again needs `--confirm`, so an old estate's residents are not messaged by a new one by mistake.
  - +234 707 000 0939 moves from demo-estate to the first customer tenant with `whatsapp-transfer`.
  - There is no resident-phone index and no "which estate?" menu: the number a message arrives on decides the estate.
- **Routing**: the Meta app's callback is estavo-hooks (`hooks.flexsourceltd.com`).
  - Inbound messages and status updates are routed by `metadata.phone_number_id`, using the registry: one number, one estate.
  - A change for a number that is in no tenant's registry entry is logged at platform level and dropped (200 to Meta).
  - WABA-level events (template status and category, quality, account alerts) carry no phone_number_id:
    - on an estate's own WABA, they are routed by WABA id to that estate;
    - on Flexsource's WABA, they are handled at platform level, because they concern the shared template pool.
  - A POST holding several `entry`/`changes` is split per tenant. The raw body is forwarded byte for byte with its signature header.
  - Each site still checks every change it receives: a change for a number that is not its own is logged, skipped and answered 200.
- **Which WABA**, set by ESTAVO Master per tenant:
  - **Flexsource's WABA**: the number uses the shared `estavo_*` template pool;
  - **the estate's own WABA**: the estate has its own templates, under the same generic names or its own.

  The registry holds `phone_number_id`, `waba_id`, `waba` (`flexsource` / `estate`) and, for staging, `test_number: true`. It refuses an estate-owned WABA id on two tenants, and any tenant on Flexsource's WABA naming a different WABA id.
- **Credentials** (access token, webhook verify token) are never in the registry or in git. ESTAVO Master sets them per tenant with an ops command (`ops/tenant.py whatsapp <tenant>`, later the console). They go to the site's settings as Password fields and to estavo-hooks for the verify token. Estate users cannot see or change them.
- **Templates**:
  - generic `estavo_*` names (`estavo_number_confirmation`, `estavo_invoice_issued`, …);
  - the estate's name is a parameter, never at the start or end of the body;
  - **the mapping (template key → template name) is per estate and explicit**: provisioning seeds it from a starter set for the tenant type (estate or rental), and from then on each estate's mapping is independent. A change to the starter set never changes an existing estate.
- **No number = email-only.** A tenant without an assigned number has WhatsApp sending disabled on its site: every notice goes by email, WhatsApp commands and links are not offered, and there is **no fallback to another number**, Flexsource's included.
- **Staging tenants use Meta's test number** from the app dashboard, never a real number (`test_number: true`, which the registry requires for a staging tenant with a number and refuses for a customer tenant).
  - **Recorded exception**: a real number may sit on a staging tenant only with `staging_real_number: true` and a `note` saying where it goes next. Today: +234 707 000 0939 (phone_number_id 1365884419946797) on demo-estate, Flexsource's WABA, "moves to the first customer tenant at onboarding" (by `whatsapp-transfer`).
- **Cost per tenant**: WhatsApp is billed per message per number. Each site's WhatsApp Status Event log gives its volume.
- **Rental tenant at launch: email only** (open decision 2). Phase 2 comes after go-live unless the client needs it earlier.

## 6. Payments: one shared Paystack account

**The platform is Paystack-only.** Every tenant is on **one Flexsource Paystack account**. All Squad-only code (the Squad adapter, webhook, the temporary transfer-account pool, its commands, jobs, settings and docs) is deleted in phase 3.

**Reference prefixes** tell tenants apart. They are enforced by the registry, and each is the tenant's `short_code` and ERPNext company abbreviation:
- **Format**: exactly 3–4 uppercase letters and a hyphen (`DEM-…`). Matching is exact up to the hyphen: `DEM-` never matches `DEMO-`.
- **Unique** per tenant across all hosts.
- **Related to the estate company**: the first letter is the company name's first letter, and every letter appears in order in the company name (DEM: Demo Estate; RNT: Rent Portal).
- **Permanent once the tenant has received a payment**: the registry marks the tenant `prefix_locked: true`. From then on the validator refuses changing the prefix, removing the lock or deleting the tenant, checked against the committed registry.

**Split at collection, for every tenant** (decided 18 Dec; replaces the interim clearing and payout settlement):
- **Each estate company is a Paystack subaccount**: its own settlement bank account under Flexsource's integration.
  - ESTAVO Master creates it at onboarding (`ops/tenant.py paystack-subaccount create <tenant>`, later the Master console), and estavo-hooks stores the subaccount code.
  - Paystack holds the **first payout to a new subaccount** until it is verified on Flexsource's dashboard, so verification is part of the onboarding checklist.
  - The tenant's live payments stay off until then. The Subscription page and the Master digest show "subaccount awaiting verification".
- **Every payment is initialised** by estavo-hooks with the tenant's `subaccount` and a per-payment **`transaction_charge` = Flexsource's share**:
  - **company-paid tenants: 0**, with `bearer=subaccount`, so the subaccount bears Paystack's fee. The payer's existing surcharge (`payments/fees.py`) still covers that fee, so the estate nets its charges.
  - **resident-paid tenants**: the Technology Service Fee settled by that payment (9.3), with `bearer=subaccount`.
  - It is undocumented whether Paystack accepts `transaction_charge: 0`. If it refuses, a company-paid tenant's subaccount is created with `percentage_charge: 0` and no `transaction_charge` is sent.
- **Recording**: on verify or webhook, both shares are taken from Paystack's `fees_split` on the transaction.
  - **The estate's books** record the full receipt against the invoices, Paystack's fee where the subaccount bore it, and the estate's net share to a "Paystack settlement" account, which is matched in Bank Reconciliation when Paystack settles.
  - **The platform ledger** (estavo-hooks) records Flexsource's fee and Paystack's fee.
- **Flow**:
  - A site asks estavo-hooks' internal API to start a session, verify a payment or refund one.
  - Paystack's webhook reaches estavo-hooks, which checks the IP and signature and forwards it to the site.
  - **Every site still rejects a foreign prefix** (logged, 200 returned).
- **Bank transfers: dedicated virtual accounts (DVA)**, one per paying customer, assigned with the tenant's subaccount (or a split code). This applies **if Paystack confirms that BVN validation is not mandatory for our case**; until then, bank transfer is not offered.
  - **Routing**: DVA payments carry Paystack's own reference, not our prefix. estavo-hooks therefore routes them by the DVA account number or customer code, from the map it keeps when it assigns them, and still checks the subaccount on the event.
  - **Licence cut-off**: a DVA cannot be "not started". At the cut-off its money still arrives, and it is recorded (9.2). Whether DVAs are deactivated at the cut-off is open decision 5.
- **Per-estate statement** of collections and fees (gross collected, Paystack fees, Flexsource fees, net to the estate) on each site, and the platform digest totals Flexsource's fees.
- **Dropped**: the "Due from Flexsource (clearing)" account, the payout command and the settlement-payout report.
- **Flexsource is the collector** (Gabriel, 18 Dec): every payment is taken on Flexsource's Paystack account. For a resident-paid tenant the split sends Flexsource's fee to Flexsource and the estate's share directly to the estate's subaccount, settled T+1. A company-paid tenant pays Flexsource through its term licence (typically 1 year) and its residents' payments go to its subaccount with a 0 split.
- **Keys**: phase 3 is built and tested on Paystack **test keys**; live keys are installed only after Flexsource's Paystack approval, and live payments stay off until then.
- **Open with Paystack**: how a refund on a split transaction is allocated between the main account and the subaccount (open decision 3).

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
| `move_out` | The move-out workflow | on | off |
| `ownership_change` | The change-of-ownership workflow | entitled, **off** (the estate turns it on) | off |
| `short_let` | Short-let units | entitled, **off** (the estate turns it on) | off |

Later switches are **recurring services** of the same kind as garbage collection. Each has a code name, a display label, an Item, an income or pass-through account, its own invoice or a share of the monthly one, and a flag for whether it counts toward suspension. They are configuration of one generic model, not new code for each:
- `service_charge`: estates and rentals, on by default for rental;
- `security_levy`: a recurring monthly security charge;
- `power` and `water`: flat-rate monthly. Metered billing is a separate module.

**Turning `access_codes` off on a site that has active codes** needs a confirmation that names how many are active. They are then expired: kept, with status Expired and the reason recorded.

**Unit suspension** (decided 18 Dec) is a status on the unit. Each enabled service decides what it withdraws while a unit is suspended; access codes, for example, stop working. A service that is off withdraws nothing, and suspension never depends on a particular service being on.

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
- **No customer-specific code** (Gabriel, 18 Dec). Every feature is built generically and ships to every tenant, new or already configured, in the same release. A request from one customer becomes a generic feature any tenant can use, enabled per tenant by the Master, never a one-off.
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
| E − 30, 14, 7 and 1 days | A notice to the tenant's Estate Presidents and Estate Administrators (email, and WhatsApp through a generic platform template), a desk banner from E − 30, a line in the platform digest |
| E − 7 days | **Payment cut-off**: no new payment sessions (the site and estavo-hooks both refuse them). Pay links and pay pages say online payment is unavailable. Webhooks are still recorded for sessions started before the cut-off, and for any transfer that still reaches a DVA (open decision 5). |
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
- **Platform digest**: a daily job on the ops host reads every tenant's licence state. It sends Flexsource one line per tenant within 30 days of expiry, in cut-off, in grace or on hold, plus Flexsource's fees per estate (section 6).

### 9.3 Method 2: resident-paid (Technology Service Fee)

**Un-parked (18 Dec)**: the split mechanics are the same path as company-paid, built in phase 3. Phase 3a adds only what is specific to the fee. Flexsource is the collector (section 6); refund allocation stays an open question to Paystack (open decision 3).
- ESTAVO is always on for the estate. The licence has no expiry, but the platform can still suspend a tenant through the registry.
- **Invoice line** "Technology Service Fee" on every invoice for estate services:
  - a percentage of the estate contribution or a fixed sum per invoice, set in the signed licence;
  - whether a charge counts toward the percentage is set per charge, and pass-through charges are excluded by default.
- **Collection**: `transaction_charge` = the fee settled by this payment, with `bearer=subaccount` (section 6). A payment that settles only fee sends the whole amount as `transaction_charge`. If Paystack refuses a charge equal to the amount, the payment goes without a subaccount.
- **Accounting, both legs**: the fee credits "Technology Service Fee Payable – Flexsource" on the estate's books, and the `fees_split` of each payment clears it. Flexsource's fee goes to the platform ledger.
- **Payments outside the gateway** (cash, transfer recorded by staff): the fee is owed by the estate to Flexsource, on a monthly statement.
- **Part-payments**: the fee is settled first, tracked per invoice.
- **Unpaid fee**: a fee still outstanding N days after its invoice's due date (configurable, default 14). The resident then loses portal self-service and notices, but not access codes.
- **Refunds** reverse both legs in ESTAVO's books. The money split of a refund follows Paystack's answer (open decision 3).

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
- **Payments (phase 3):**
  - every initialise carries the tenant's subaccount and the right `transaction_charge` (0 for company-paid);
  - both shares are recorded from `fees_split`;
  - a webhook from a non-Paystack IP or with a bad signature gets 404 and nothing is stored as valid;
  - a DVA payment is routed by account number;
  - a tenant whose subaccount is unverified cannot take live payments;
  - a site never holds the Paystack key.
- **Technology Service Fee (phase 3a):**
  - the fee line as a percentage and as a fixed sum, with the per-charge basis;
  - part-payment settles the fee first;
  - an offline payment leaves the fee owed and appears on the monthly statement;
  - an unpaid fee withdraws self-service and notices but keeps access codes;
  - a refund reverses both legs.

## 10. Accounts and roles

- **ESTAVO Master**: the full superuser ("god" profile).
  - **Rights**: on every tenant it has System Manager and Administrator-equivalent rights, plus licence, subscription, feature, payment, payout and export control.
  - **Impersonation**: it can **impersonate any user** (Estate Administrator or occupant) with Frappe's own impersonation (a role holding the `impersonate` permission on User). Frappe records it in the Activity Log and in document versions (`impersonated_by`).
  - **Impersonation notices are kept** (decided 18 Dec): Frappe's in-app alert and "Security Alert" email go to the impersonated user. The **reason is mandatory and shown to the user**.
  - **Logging**: every Master action and impersonation is logged on the site, in a read-only Master Action Log that tenants cannot edit or delete, and centrally (on the ops host, later in estavo-master). Each entry records the action, the target, the reason and the link id.
  - **Never through a tenant's login page.** It opens a tenant, or a specific user, from the Master console with a **one-time, short-lived signed link**:
    - Ed25519, with its own Master key, separate from the licence key;
    - the audience is the site;
    - it expires after about 60 seconds and is used once (nonce stored on the site);
    - an optional "as user" target, and a mandatory reason.
  - **The link opens a session** as the site's own Master user, a system user with no password, hidden from tenant user lists and out of the Estate Administrator's reach, then impersonates the target if one was given.
  - **Master credentials typed on a tenant domain fail like an unknown user.**
  - **Until estavo-master exists**: `ops/master.py open <tenant> [--as <user>] --reason "…"` mints the link on the server. Other actions are ops commands: `ops/license.py`, `ops/features.py`, and `ops/tenant.py record-payment | paystack-subaccount | export | create-estate-admin`.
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
  - The Master creates the **first Estate President and Estate Administrator at onboarding** (their passwords are set by emailed links).
  - No tenant user gets System Manager.
- **Estate-level roles** (Gabriel, 18 Dec, corrected the same day; built in 1b). Roles are per estate (per site): the role definitions and their permissions ship in the code, identical for every estate; **provisioning creates the full set on every estate**; **assignments live only in each estate's own site**, so a user on one estate does not exist on another.

  | Role | Does | Never |
  |---|---|---|
  | **Estate President** | estate governance: reads all estate reports, finances, documents and history; approves sensitive actions (below); the only estate role that appoints or removes an Estate Administrator; receives estate digests and licence notices | day-to-day data entry; System Manager rights |
  | **Estate Administrator** | full estate operations; creates staff and assigns roles below its own level; switches granted services | appointing another Estate Administrator; System Manager rights |
  | **Estate Office** | units, occupants, move-in/out, notices, issues, access-code administration | billing, estate settings |
  | **Finance Office** | billing, invoices, payments, receipts, statements, finance reports | estate settings |
  | **Auditor** | reads finance and operations: reports, history, documents | create, edit, delete, submit or cancel anything |
  | **Security Gate** | gate check-in and check-out, code verification, manual gate entries | anything else |
  | **Landlord** (portal) | owns units: sees its units' occupants and tenants, gets statements for its units, can pay on a tenant's behalf | desk |
  | **Resident** (portal) | its own portal only | desk |

  - **Levels**: ESTAVO Master > Estate President > Estate Administrator > Estate Office = Finance Office > Auditor = Security Gate > Landlord = Resident. **A role assigns only roles below its own level**; nobody on the estate can assign System Manager or the Master role. A person can hold both Landlord and Resident.
  - **Old role names are removed** and every permission check moves to this set: Estate President → Estate President; Estate Manager → Estate Office; Estate Accountant → Finance Office; Estate Auditor → Auditor; Security Gate stays Security Gate; the portal roles → Resident and Landlord. Rental tenants rely on Landlord.
  - **ESTAVO Master is created on every site at provisioning**, from inception: the site's Master user with every role and System Manager-equivalent rights, entered only through the signed Master link, never through the login page.
  - **The first Estate President and Estate Administrator are created at onboarding by the Master** (`ops/tenant.py create-estate-president | create-estate-admin`), not by provisioning, which only creates the role set and the Master user.
  - **Approvals (Estate President)**:
    - **waivers and discounts, write-offs, and refunds** above the estate's threshold for that kind (Estate Settings; default 0, so every one needs approval) are created as *pending approval* and take effect only when an Estate President approves them;
    - **changes to charge and levy definitions** (amounts, new levies, removed levies; a unit's amount raised above the schedule) always wait for approval;
    - **no approval** for assigning units to existing charges, the estate's first charge set-up at onboarding, or routine occupant changes;
    - the requester sees the request pending; the President approves or rejects with a reason; both are logged; a rejected request changes nothing; nobody approves their own request.
  - **Tests per role**:
    - each role can do its own job and is refused outside it;
    - the Auditor can read, and every write (create, edit, delete, submit, cancel) is refused;
    - no role can assign a role at or above its own level, and nobody on the estate can assign System Manager or the Master role;
    - an Estate Administrator cannot appoint another Estate Administrator; an Estate President can;
    - a waiver, write-off or refund above the threshold, or a change to a charge or levy definition, waits for the President and takes effect only on approval; below the threshold it takes effect at once; a rejection changes nothing;
    - a Landlord sees its units' occupants and statements and can pay for a tenant, and sees nothing of other units; a person holding Landlord and Resident gets both views;
    - a user created on one estate does not exist on another.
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
  - onboarding creates exactly one first Estate President and one first Estate Administrator.

## 11. Operations

- **Releases**: one image for all tenants. Migrate **site by site**: maintenance mode on, pre-migrate backup, `bench --site <site> migrate`, smoke check, maintenance off, next site. A failure stops the rollout, and the failed site's backup is the rollback point.
- **Backups**: per site (`bench --site <site> backup --with-files`, including `site_config.json`) to `r2:<bucket>/<r2_prefix>/…` (each tenant's own prefix), encrypted with **age to a single Flexsource public key** (`ops/platform.yaml` `backup.age_recipients`). The private key is never on the server: the host writes backups it cannot read. The server checks integrity (SHA-256, age header); the full restore test decrypts on the key holder's Mac and pipes the tar back (`ops/backup.py verify <tenant> <file> --decrypted -`). They run nightly for every active tenant site.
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
  - each estate a subaccount, with a per-payment split (0 for company-paid);
  - prefixes as in section 6;
  - the key only in estavo-hooks, IP-whitelisted to billing-main;
  - Paystack webhooks limited to Paystack's IPs.
- **Licensing (section 9)**:
  - a missing or invalid licence alerts Flexsource and starts grace;
  - hold invoices silently;
  - the Master records payments during hold;
  - the fee basis is per charge, with pass-through charges excluded;
  - a fee is unpaid after N days (default 14);
  - phase 3a is un-parked; refund allocation is a question to Paystack.
- **Business model** (18 Dec): Flexsource is the collector. Resident-paid tenants: Paystack subaccount split, Flexsource's fee to Flexsource and the estate's share directly to its subaccount, T+1. Otherwise company-paid on a term licence, typically 1 year. Phase 3 starts on Paystack test keys; live keys after Flexsource's Paystack approval.
- **Accounts**: the ESTAVO Master, Administrator and Estate Administrator model of section 10. Impersonation notices are kept, with the mandatory reason shown to the user.
- **estavo-master**: no published port, on its own `estavo_master` network, and Gabriel connects the Twingate connector.
- **Unit suspension** is a status, and each enabled service decides what it withdraws (8.1).
- **Repository**: no `upstream` remote and no sync (Gabriel updated `CLAUDE.md`).
- **Rental go-live**: rental defaults (5r) first; email-only at launch.
- **WhatsApp (section 5)**: one number per estate, routed by phone_number_id; Flexsource's or the estate's own WABA per tenant; no number = email-only with no fallback; staging on Meta's test number, except +234 707 000 0939 on demo-estate as a recorded temporary exception until the first customer tenant's onboarding.
- **No customer-specific code** (8.3): a customer's request becomes a generic, Master-enabled feature for every tenant.
- **Working mode**: phases are built in order without pausing; implementation decisions within the spec are made by Claude and logged below with a reason.

Decision log (implementation choices within the spec, one line each):
- *18 Dec, stack*: the database health check gets a 600 s start period, because first initialisation took ~3 min on billing-main's disk.
- *18 Dec, install*: System Settings session expiry is 170:00 (Frappe's default), not 72:00, because guard sessions need at least 168 h and 72:00 failed the setup wizard.
- *18 Dec, 1a*: a licence is valid through its expiry date (estate calendar date); the cut-off starts on E − 7; a 1-month demo from 18 Dec runs to 17 Jan, so periods are whole months/years without overlap.
- *18 Dec, 1a*: when daily runs were missed, only the latest warning threshold crossed is sent, so residents' admins never get two warnings at once.
- *18 Dec, 1a*: the licence document stays out of the database and DocTypes entirely, so no desk, REST or database edit can change it.
- *18 Dec, 1a*: on hold, guests (the login page included) see the resident text; only /app and /desk show the desk text, so residents never see licence wording.
- *18 Dec, 1a*: on hold, Meta's webhook still answers (replies are refused) so Meta does not disable the callback; Frappe's and ERPNext's own jobs keep running with e-mail muted, and only ESTAVO jobs stop.
- *18 Dec, 1a*: manual gate entries are a write-once Manual Gate Entry record, because Access Code Use needs a code that is not checked on hold.
- *18 Dec, 1a*: a test site with no licence runs as licensed (tests set the state they test), so the existing suite is unaffected.
- *18 Dec, 1a*: licences for customer (non-staging) tenants need `--confirm --requested-by` and log the requester (Gabriel's rule).
- *18 Dec, 1a*: `ops/license.py issue --mode term` defaults to 1 year, the typical term (Gabriel's business model).
- *18 Dec, 1b*: the gate role keeps the name "Security Gate" (a slash is awkward in a role name). (Superseded by Gabriel's correction: Estate President stays a governance role, Estate Manager maps to Estate Office, Landlord stays a portal role.)
- *18 Dec, 1b*: the per-estate threshold applies to waivers/discounts, write-offs and refunds, each with its own amount, default 0 (every one needs approval until the estate raises it); levy and charge changes always need approval, since they have no single amount.
- *18 Dec, 1b*: nobody approves their own request, so a President who raises a waiver needs another President (or the Master).
- *18 Dec, 1b*: licence notices (9.2) go to Estate Presidents and Estate Administrators.
- *18 Dec, 1b*: 1b grows from 10–13 to 15–18 days for the role remap (about 800 references across code, DocPerms and fixtures) and the approval workflows.
- *18 Dec, 2*: Flexsource's WABA id may be left empty until phase 2 (it is one platform value); an estate-owned WABA id is required and unique.
- *18 Dec, 1b*: approvals hold what a person does in desk; the platform's own automated runs (billing, settlements, jobs) and the Master are not held, so a missing President never stops billing.
- *18 Dec, 1b*: a changed charge (the charge schedule, a unit's waiver or override) is not saved: its new state waits on the Approval Request and is applied on approval, so nothing half-applies; a write-off, discount, credit note or refund is refused at submit until approved, then submitted again.
- *18 Dec, 1b*: the Auditor is ERPNext's existing "Auditor" role, so ERPNext's read rules for it apply without copies.
- *18 Dec, 1b*: the Master link is signed with its own key (master-2026-1 in ~/.config/estavo/master/), separate from the licence key, so either can be rotated alone; links live 60 s and are used once.
- *18 Dec, 1b*: estate configuration that was "System Manager only" (announcement limits, landlord clearance per block, archive/purge) becomes the Estate Administrator's, since no estate user holds System Manager; the payment gateway and missed-payment checks stay the Master's.
- *18 Dec, 1b*: check_stack.sh and the click-through enter through a Master link; they also check that Administrator is refused exactly like an unknown user.
- *18 Dec, 1b (Gabriel)*: the President approves changes to charge and levy definitions (amounts, new levies, removing levies; a unit's amount raised above the schedule counts as one) and, above the estate's thresholds, waivers and discounts (a unit's charge waived or set below the schedule), write-offs and refunds. Assigning units to existing charges (adding or removing a unit's charge, who pays it, on or off), the estate's first charge set-up at onboarding (no schedule yet, or the `estavo_onboarding` flag) and routine occupant changes need no approval.
- *18 Dec, 3*: payments use Paystack's hosted checkout (transaction/initialize, redirect to `authorization_url`, bank transfer among its channels) with the estate's subaccount, `transaction_charge` and `bearer=subaccount`; the old per-payment transfer account is gone. Checkout needs no BVN or DVA approval, so phase 3 works on test keys today.
- *18 Dec, 3*: dedicated virtual accounts are built but off (`HOOKS_DVA_ENABLED=0`) until Paystack answers the BVN question (QUESTIONS.md).
- *18 Dec, 3*: each site gets its own estavo-hooks credential (`ops/tenant.py hooks-credential`); calls and forwarded events are signed HMAC-SHA256 over timestamp and body, refused outside 5 minutes. A site never holds a Paystack key, so a compromised site cannot move money for another estate.
- *18 Dec, 3*: the estavo-hooks ledger is SQLite on its own volume, append-only by triggers: one writer, small volume, nothing to run beside it; it can move to MariaDB later without changing the API.
- *18 Dec, 3*: estavo-hooks reads the licence copies in `~/estavo-stack/licences/<tenant>/` (newest valid) to refuse new payment sessions after the cut-off, so it needs no call into the site.
- *18 Dec, 3*: the Gateway Transaction field `squad_transaction_ref` keeps its name (relabelled "Paystack reference") to avoid a column rename in reports and data.
- *18 Dec, 3*: the Squad-only patches, adapter and pool are deleted, not migrated: ESTAVO serves new estates only.
- *18 Dec, 3*: estavo-hooks runs as two services from the same image: `hooks` (internal API, no published port) and `hooks-public` (only POST /paystack/webhook), published on port 8043 (free on billing-main); `ESTAVO_NPM_ADDRESS` names the proxy whose forwarded client IP is trusted.
- *18 Dec, 3*: the reference prefix is the tenant's company abbreviation; once a tenant has taken a payment its prefix is locked (`ops/tenant.py lock-prefixes`).
- *18 Dec, 4*: one module (`estate_ops/branding.py`) answers who the estate is, read from the site's Estate Settings and its own URL on every call; nothing else in the code names an estate. Branding fields added to Estate Settings: display name, portal title, sign-in text, logo, favicon, page description, email sender name and footer, office email, the WhatsApp number shown.
- *18 Dec, 4*: WhatsApp templates are renamed `estavo_*` with neutral wording ("Estate notice:", "your estate account") and the footer "Powered by ESTAVO", because templates on Flexsource's WABA are shared by every estate; button links carry a `{PORTAL}` placeholder filled from the site's URL at submission. The estate-name parameter and per-estate mappings stay in phase 2.
- *18 Dec, 4*: free-text messages keep exactly the template wording (the existing tests require it); subjects and the owner-confirmation prompt use the estate's name.
- *18 Dec, 4*: the platform's service users move to `@estavo.invalid` (payment.gateway, whatsapp.service, resident.link), the same on every site; a patch renames them on sites provisioned earlier, so owner/modified-by history follows.
- *18 Dec, 4*: the main staff workspace is "Estate" (renamed by a patch on existing sites); app metadata names ESTAVO and Flexsource.
- *18 Dec, 4*: deleted, not relocated: the Willcrown register loader, the Flat-13 rule, the automatic tick on Willcrown buildings, the Willcrown audience, the Willcrown address format, and three patches that only fixed the forked estate's data (spelling, two retired templates).
- *18 Dec, 4*: the starter charge schedule (dues, LAWMA, access code by unit type) stays as a neutral starting point a new estate edits at onboarding (no approval needed then); it names nobody.
- *18 Dec, 4*: the sign-in page keeps Frappe's template; the estate's sign-in text replaces its heading with a small script, and `app_name` (Website and System Settings) follows the estate when Estate Settings is saved and at provisioning. The web app manifest is served per site at `/api/method/estate_ops.branding.manifest`.
- *18 Dec, 4*: the acceptance test is two parts: `utils/test_spelling.py` fails on any shipped file naming the forked estate (the pattern lives in `utils/forked_names.py`, exempt with the two migration patches), and `ops/check_generic.sh` fetches the rendered pages and every `/assets` file through each site's Host and scans the site's settings records.
- *18 Dec, 5r*: the site's tenant type lives in its site config (`estavo_tenant_type`), written by provisioning from the registry on every run; no estate user can change it. Until signed entitlements (phase 5), a tenant is entitled to its type's base set: an estate to every service, a rental to none of access codes, fines and move-out.
- *18 Dec, 5r*: one module (`estate_ops/services.py`) declares each service once: its switch, defaults per tenant type, DocTypes, reports, number cards, endpoint modules, portal pages, WhatsApp commands, charge Items and jobs. Enforcement reads that declaration: permission hooks on its DocTypes (has_permission and an empty list query), a before_request check on its endpoints, reports, REST resources and pages, a `@services.job` decorator on its scheduled jobs, the WhatsApp menu and dispatcher, and the billing line builder (`fee_lines`, which every total uses).
- *18 Dec, 5r*: desk visibility rebuilds our workspaces from their fixtures without a switched-off service's shortcuts and number cards, and hides its links (Frappe's workspace links have a hidden flag, shortcuts and cards don't); deterministic, so switching back on restores exactly the release.
- *18 Dec, 5r*: switching access codes off while codes are active is refused on a plain save; the "Switch off access codes" action shows the count and must be confirmed with it, then expires them (kept, status Expired, reason recorded).
- *18 Dec, 5r*: phase 5r enforces access codes (gate included), fines and move-out; the other switches in 8.1 (garbage collection, levies, ownership change, short-let) and the recurring-service model come with entitlements in phase 5.
- *18 Dec, 6*: a backup is `bench backup --with-files --compress` (database, files and site_config), streamed out of the container as one tar and encrypted with openssl AES-256 (PBKDF2, 200,000 iterations) under the tenant's own key in `~/estavo-stack/secrets/backup/<tenant>.key` (mode 600, never printed, never replaced); Frappe's backup command has no encryption of its own. Local copies keep the newest 14 per tenant; R2 copies (rclone, `r2:<bucket>/<r2_prefix>/`) follow the bucket's lifecycle rule.
- *18 Dec, 6*: the restore test loads the database into a throwaway MariaDB container with no network and compares key row counts with the live site, so it never creates or drops a site in the estavo stack. On billing-main's busy disk it takes about 40 minutes for a small site; first run (rent-portal, 18 Dec) passed.
- *18 Dec, 6*: releases go site by site with `ops/migrate_all.sh` (maintenance on, pre-migrate backup, migrate, ping through the site's Host, maintenance off); the first failure stops the rollout with that site left in maintenance mode.
- *18 Dec, 6*: the nightly backup schedule is a user crontab line on the host, waiting for Gabriel's OK because it sits outside the estavo stack (QUESTIONS.md).
- *18 Dec, 7*: demo data is `estate_ops/demo_seed.py`, run by provisioning on staging tenants only (the registry's `staging` flag becomes site config `estavo_staging`; the seed refuses without it), once per site. An estate gets 20 units (standalone, terrace, flats, some owner-occupied); a rental tenant gets 12 with one landlord per block. This month's bills are raised by the real billing run.
- *18 Dec, 7*: demo people are fictional ("Demo-" surnames), with no phone numbers and email addresses under `demo.estavo.invalid` (never delivered), not verified and not opted in, so demo-estate's real WhatsApp number (the recorded exception in section 5) can never message them. Gate and WhatsApp walk-throughs use the test recipients Gabriel registers.
- *18 Dec, 2*: "split per tenant" with "forwarded byte for byte with its signature" is done by sending the whole signed body to every tenant a POST concerns (re-cutting the body would break Meta's signature); each site takes only its own number's changes and logs the rest. estavo-hooks verifies the signature itself first, stores the body once (append-only `wa_events`, one `wa_forwards` row per tenant) and retries failed forwards.
- *18 Dec, 2*: Meta's subscription check is per app, so estavo-hooks accepts the platform verify token or any tenant's own; the Meta app secret is platform-wide (`secrets/hooks/whatsapp_app_secret`) and is copied to each site with its credentials, since the site verifies the forwarded signature too.
- *18 Dec, 2*: credentials go to the site's site_config (via `ops/tenant.py whatsapp`, never printed), not to Password fields: estate users cannot read or change site_config at all, which is stronger than a Password field they could overwrite.
- *18 Dec, 2*: email-only is the site config `estavo_whatsapp: 0`, written by provisioning when the registry has no number. It is enforced in the WhatsApp client (every send and upload refuses), in notify (no WhatsApp attempt and no "missing template" record) and in the webhook (nothing taken). A site without the key at all (development, tests) keeps the earlier behaviour.
- *18 Dec, 2*: the per-estate mapping is the existing Estate Settings template fields. Provisioning records the estate's starter set (`wa_template_set`: estate, or rental with the 12 messages a rental uses) and fills names from approved templates; later approvals fill only empty fields of messages in that estate's set, never replace a name the estate chose, and a change to a starter set in a later release never touches an existing estate.
- *18 Dec, 2*: on Flexsource's WABA the estavo_* templates are one shared pool: an estate's site never creates or deletes them (refused), only reads their status. On the estate's own WABA, the site manages its templates and a template event refreshes its statuses.
- *18 Dec, 2*: on an email-only site the portal says "contact the estate office", "log in" or "Forgot password" where it would say to send a WhatsApp command (`whatsapp_on` in the website context). Still to do: the platform-level handling of Flexsource-WABA template events (today stored in the ledger and visible there).
- *18 Dec, 5*: entitlements are their own signed document (`"type": "entitlements"`, its own payload keys) with the licence key and public keys, so neither can pass as the other. The signing is a subcommand of `ops/license.py` (the only code that opens the key); `ops/features.py grant|revoke|show|ensure|list` computes the complete new grant list and calls it. A customer tenant needs `--confirm --requested-by`, as for a licence; provisioning grants the base set automatically to staging tenants only.
- *18 Dec, 5*: the features are declared once in `estate_ops/feature_list.py` (no Frappe, so the ops host reads the same list); `estate_ops/features.py` verifies the site's document (cached five minutes, cleared on install) and backs `feature_enabled`; `services.entitled` is now that check. Base sets: an estate gets all seven services, a rental gets levies.
- *18 Dec, 5*: the new switches reuse the estate's existing ones where they exist: `garbage_collection` is LAWMA enabled, `short_let` and `ownership_change` are the lifecycle switches (whose checks now also need the grant); `levies` is a new switch. Short-let and change of ownership stay off by default on an estate (the 5 Dec decision; change of ownership needs the landlord portal first). Confirmed by Gabriel on 19 Dec: both are entitled on every new estate but switched off until the estate turns them on; 8.1's table now says so.
- *18 Dec, 5*: still to do in phase 5: the recurring-service model (service charge, security levy, power, water), the 8.2 rename of LAWMA to the generic garbage collection label. The Subscription page now lists the grants read-only, with each granted service shown as switched on or off.
- *18 Dec, 3a*: the fee terms are a `fee` object in the signed licence, present only for method `resident` (basis percent, at most 20, or fixed in kobo; unpaid_days 1-90, default 14); a resident-paid licence is perpetual. `ops/license.py issue --method resident --mode perpetual --fee-percent P | --fee-fixed-naira N`.
- *18 Dec, 3a*: "per charge" is per Item (`estavo_fee_basis`, on by default); the garbage collection Items never count, and a garbage-collection-only invoice has no fee, percent or fixed. The fee line is added before validation on a draft invoice, so ERPNext's totals include it, and its income account is "Technology Service Fee Payable - Flexsource".
- *18 Dec, 3a*: fee first is computed, not stored per payment: the fee settled on an invoice is min(fee, amount paid on it); a gateway session's `transaction_charge` is the outstanding fee on the invoices its allocation reaches. A fee-only payment that Paystack refuses with the whole amount as the charge goes without a subaccount and is recorded in the ledger as all Flexsource's.
- *18 Dec, 3a*: an unpaid fee pauses portal self-service (sent to the pay page) and notices, except paying, bills, receipts, statements, access codes and the visitor-pass notices that are part of using codes; paying the fee lifts it at once (it is evaluated on each request, not stored).
- *18 Dec, 3a*: refunds reversing both legs wait on open decision 3 (Paystack's answer on how a refund is split), since the site has no gateway refund booking yet; nothing is built for them.
- *19 Dec, 6 (Gabriel)*: backups switch from per-tenant symmetric keys to age public-key encryption to one Flexsource recipient; the private key never comes to the server, so a compromised host cannot read past backups. The restore test therefore runs with the decryption off-server (`--decrypted -`); the server alone checks SHA-256 and the age header. Per-tenant R2 prefixes stay. age comes from Ubuntu's package (on billing-main unpacked into `~/estavo-stack/tools/age` without root until it is installed system-wide). Older `*.tar.enc` backups stay readable with their old keys until those are retired.
- *18 Dec, 1b*: the old roles are retired by a patch (`retire_old_roles`): their users and every stored link to them (role tables in settings, reports, workspaces) move to the new names, their permission rows and the staff roles' stray hash-named rows go, then the fixture is the whole permission set. Needed on any site built from the forked code; a new estate has nothing to retire.
- *18 Dec, 1b*: from the role table, staff are appointed only by the Estate Administrator and above (and only below the actor's level): an Estate Office cannot appoint a Security Gate. The Estate Administrator writes Estate Settings (it switches granted services; charge changes still go to the President), and the Estate Office writes and creates Units.
- *18 Dec, 1b*: the Master user holds every estate role except Auditor, since an Auditor account holds no other role and expires.
- *19 Dec, 1b*: the Estate Office writes and creates Units, while Blocks and Buildings (the estate's layout) stay the Estate Administrator's; the Administrator records refunds (full operations; the refund itself still needs the President's approval); the Former Residents report is for the President, Administrator, Office and Auditor.
- *19 Dec, 1b*: "Auditor" is now also the name of ERPNext's built-in role, whose standard rows grant email and share on some doctypes. The auditor set-up overrides them on every such doctype, so the estate Auditor keeps read, print, export and report only. Approval Request and Master Action Log are system-written (read-only for everyone); System Manager reads the Master Action Log.
- *19 Dec, 1b*: a changed app JSON record must carry a newer `modified` (Frappe skips it otherwise and the site keeps the old one, as 1b's report roles and workspaces did); CI checks it (`tools/check_json_stamps.py`). (Fixtures are imported with force on every migrate, so the check skips them.)
- *19 Dec, 1b*: this Frappe refuses a User on the reserved `.invalid` domain outside tests, so the Master user is `master@estavo.example` and placeholder resident logins default to `@residents.example`; both are placeholder domains the email filter never mails, and `@residents.invalid` is still recognised. Found when migrate reached the after-migrate hooks for the first time on the test site (earlier migrates had stopped at the role-profile lock, unseen because the test runner discarded migrate's output; it now stops on a failed migrate).
- *19 Dec, 2 (Gabriel)*: WhatsApp numbers are unique platform-wide by id and by E.164 number; they move only by the assign/release/transfer commands, which log both sides; reusing a released number needs `--confirm`; estavo-hooks routes a doubly claimed number to nobody. A registry `phone_number` is now required with every `phone_number_id`, so both can be checked. The history is per tenant file plus `platform.yaml`, so it survives a tenant file being removed.

Open:
1. **Generic template wording** (section 5): approve the template set before it is submitted to Meta. Draft for review: `docs/whatsapp-template-set.md` (19 Dec), with six points to decide.
2. **Rental tenant's WhatsApp** (section 5): whether phase 2 must come before go-live; Gabriel confirms with the client.
3. **To ask Paystack**:
   - how a refund on a split transaction is split between Flexsource and the estate;
   - whether BVN is mandatory for DVAs in our case;
   - whether `transaction_charge: 0` is accepted.
4. **Origin protection for estavo-hooks** (4.1): the webhook IP allowlist relies on the client IP that Cloudflare passes through NPM. If NPM's origin port is reachable from anywhere but Cloudflare, that IP can be forged. Confirm that NPM accepts only Cloudflare, or treat the signature as the only real control.
5. **DVAs at the licence cut-off** (6, 9.2): deactivate each tenant's DVAs at the cut-off and reactivate them on renewal (transfers then bounce back to the payer), or keep them open and record what arrives.

## 14. Phases and estimates

Working days of build and test. Phases are built one after another without pausing, each reported once when it is done. **Order: 0 → 1 → 1a → 1b → 3 → 4 → 5r → 6 → 7 → rental go-live, then 2, 5 and 3a.**

| Order | # | Phase | Estimate |
|---|---|---|---|
| 1 | 0 | CI guard: publishes only to `ghcr.io/traderg47/estavo-platform` (done) | 0.5 d |
| 2 | 1 | Registry and provisioning: `ops/tenants/*.yaml` with checks (prefix rules), the `estavo` stack with routing by Host and a 404 for unknown hosts, `provision_tenant.sh`, the domain map, the two staging sites; Frappe v16.67.0 / ERPNext v16.64.0 and a click-through of desk and portal | 3–4 d |
| 3 | 1a | **Licensing** (9.1–9.2): signed licence and `ops/license.py`, registry log, verification, missing/invalid licence → alert and grace, demo banner and warnings, payment cut-off, grace of 1–4 weeks, hold with the platform texts and silent invoicing, record-only webhooks, gate manual verification, scheduler and notice guard, platform digest, tests (9.4) | 7–9 d |
| 4 | 1b | **Accounts and roles** (section 10): Estate Administrator across the code, DocTypes, reports, JS and fixtures, and on ERPNext DocTypes; the estate role set (Estate President, Estate Administrator, Estate Office, Finance Office, Auditor, Security Gate, Landlord, Resident) with levels and every old role name mapped and removed; President approvals with per-estate thresholds; guarded user creation; Administrator refused on tenant domains; the site's Master user and role, the signed one-time Master link (key, nonce, expiry, audience), impersonation and the Master Action Log, `ops/master.py` and `ops/tenant.py`; the Master user and the role set created at provisioning; first Estate President and Estate Administrator created by the Master at onboarding; Subscription page; `check_stack.sh` without Administrator over HTTP; tests per role and for approvals | 15–18 d |
| 5 | 3 | **Payments, Paystack only, split at collection** (sections 4.1, 6): **estavo-hooks** (public webhook-only listener behind NPM with the Paystack IP allowlist and signature check, internal API on the Docker network only, the IP-whitelisted Paystack key, forwarding by prefix and by DVA, licence cut-off, the platform ledger); subaccount per tenant (`paystack-subaccount` command, verification gate); initialise with subaccount and `transaction_charge`; both shares recorded from `fees_split`; DVAs with the tenant's split (if BVN isn't required); sites calling estavo-hooks and rejecting foreign prefixes; prefix lock after the first payment; per-estate statement of collections and fees; deleting all Squad code; tests | 9–12 d |
| 6 | 4 | **Generic release** (section 7), customer-facing first: delete everything specific to the forked estate; per-site branding and neutral ESTAVO defaults, per-site manifest, links from the site's URL, wording and WhatsApp number from settings; generic fixtures; the page and `/assets` scan | 6–8 d |
| 7 | 5r | **Rental defaults** (8.1): the `service_enabled` framework; for rental tenants, access codes, gates, fines and move-out hidden, endpoints refusing, jobs skipping; defaults at provisioning; tests | 5–7 d |
| 8 | 6 | Per-site backups and operations | 2–3 d |
| 9 | 7 | Staging tenants: seeded demo estate (no real residents) and the rental tenant | 1–2 d |
| 10 | 2 | WhatsApp per tenant (section 5) on estavo-hooks: one number per estate routed by phone_number_id, estate-owned or Flexsource WABA (WABA events by WABA id or at platform level), credentials set by Master (`ops/tenant.py whatsapp`), explicit per-estate template mapping seeded by tenant type, email-only without a number (no fallback), staging on Meta's test number; tests: routing, unknown number, split POST, own/shared WABA events, email-only site sends nothing by WhatsApp, mapping independent after seeding | 5–7 d |
| 11 | 5 | **The rest of the switches, features and entitlements** (8.1–8.3): signed entitlements and `ops/features.py`, feature declarations and guards, `on_enable` hooks, estate switches within entitlements, `access_codes` switchable on estates, `garbage_collection`, levies, fines, move-out, ownership change and short-let switches, recurring-service model, tests | 7–9 d |
| 12 | 3a | **Technology Service Fee** (9.3), on the split path built in phase 3: fee line and per-charge basis, fee-first allocation per invoice, fee as `transaction_charge`, offline fees owed and the monthly statement, unpaid-fee restrictions, refunds reversing both legs; tests. Refund allocation waits on Paystack's answer | 7–9 d |
| — | 8 | estavo-master console (4.2): not yet scheduled; until then ops commands | about 6–8 d |

Total: about 68–89 working days, or 61–80 without 3a, plus the Master console.
- **Phase 4** is 6–8 d, down from 8–10: delete, don't relocate, and no seed that keeps an old look.
- **Phase 5** is 7–9 d, down from 9–12: no grandfathering, and garbage collection is a straight rename with no data to carry over.
- **Phase 1a** is 7–9 d, down from 8–10: no existing tenants to license before the release, and no other host.
- **Phase 1b** is 10–13 d, up from 9–12: the signed Master links, impersonation and the Master Action Log, with no migration of existing admins.
- **Phase 3** is 9–12 d, up from 8–10: subaccounts, the split, recording both shares, DVA routing, the IP checks and the platform ledger replace the simpler clearing and payout path.
- **Phase 3a** is 7–9 d, down from 13–17: the split mechanics move into phase 3, and it is no longer parked.

**When the rental tenant could go live**: after phase 7, about 46–60 working days from Monday 21 Dec 2026. That is **between 25 February and 19 March 2027**, counting Nigerian public holidays (25 and 28 Dec, 1 Jan, and Eid al-Fitr around 10–11 Mar) but no waiting between phases for review. It also needs:
- the DNS and NPM entries for the tenant domains and `hooks.flexsourceltd.com`;
- Flexsource's Paystack account, with test keys before phase 3 testing and live keys before go-live, its secret key IP-whitelisted to billing-main;
- the rental tenant's Paystack subaccount, created and verified on the dashboard before its first live payment.
