# ESTAVO multi-tenancy: one platform, many tenants

Status: design, revised 18 Dec 2026. Gabriel's goal: turn the current Kingsbay implementation into a multi-tenant ESTAVO platform with (1) permissions isolated per tenant, (2) tenant identification and routing by domain name, and (3) a separate WhatsApp number and messaging per tenant. First tenants: Kingsbay Estate (existing) and a rent billing business (new).

Code: `TraderG47/estavo-platform`, a detached fork of `TraderG47/estate_ops` (shared history, independent repo). Kingsbay production keeps building from `estate_ops` / `estate-erp` until the multi-tenant release ships (section 9).

---

## 1. The model: one Frappe site per tenant

ESTAVO runs as **one bench (one image, one set of containers) with one Frappe site per tenant**. Frappe resolves every request to a site by the **Host header** (or `X-Frappe-Site-Name`), matched to a folder under `sites/`. Each site has its **own database, files, users, roles, settings and secrets**.

| Requirement | How the model meets it |
|---|---|
| Permissions per tenant | Separate database and user table per site. A user, role or permission in one tenant does not exist in another. Within a tenant, the existing roles and Company restrictions stay as they are. |
| Domain identification and routing | Each site is named after its primary domain; extra domains map to it in the frontend nginx (section 3). |
| Separate WhatsApp per tenant | WhatsApp credentials and number live in each site's settings; each number's message webhooks go to its own tenant's domain (section 4). |
| Payments per tenant | Each tenant has its own gateway account by default; webhook URLs use the tenant's domain (section 5). |
| Backups, restore, retention | Per site, with its own R2 prefix. Restoring one tenant never touches another. |

Kingsbay is **already a site** (`portal.kingsbayestate.com.ng`). It stays exactly where it is: no data migration. New tenants are new sites on the same bench.

**Not chosen:** one ERPNext Company per tenant on a single site. It would need new routing and isolation code throughout, and a mistake in one permission could expose one tenant's residents to another.

## 2. Tenant registry and provisioning

- **Tenant registry**: `tenants/<tenant>.yaml` per tenant, with tenant id, display name, short code (reference prefix, e.g. `KBE`, `RNT`; **unique across tenants, enforced**), tenant type (`estate` / `rental`), site name (= primary domain), extra domains, WhatsApp phone_number_id and WABA id, payment gateway provider and account owner (tenant / Flexsource), R2 backup prefix, status (active / suspended). **No secrets in the registry.** Secrets stay in `~/gitops/secrets/<tenant>-*.env`.
- Where the registry lives (an `ops/` folder in `estavo-platform` or a separate `estavo-platform-ops` repo) is decided before phase 1; it must not live in Kingsbay's production gitops.
- **`provision_tenant.sh <tenant>`** (idempotent): `bench new-site <primary-domain>`, install `erpnext` + the ESTAVO app, set the encryption key (recorded off-server by Gabriel), apply fixtures, create the tenant's Company and Estate Settings from the registry, regenerate the frontend domain map, load secrets with the existing never-print bench commands, set up backups, print the webhook URLs to register.
- **`deprovision` is never automatic.** Suspending a tenant (maintenance mode on its site) is a registry change plus one command; deleting a site needs a backup and Gabriel's explicit OK.
- **Platform admin:** ESTAVO Master acts through the control plane (ops commands), never through a tenant login. Section 13 has the account model. There are no shared users across sites.

## 3. Domains and routing

- **Site name = primary domain.** Frappe finds the site by matching the Host header to the site folder name. `bench setup add-domain` only feeds bench's own nginx generator, which the container setup does not use, so it is not relied on.
- **Frontend site resolution:** `FRAPPE_SITE_NAME_HEADER` must resolve per request (`$host`, or an nginx `map $host $site` for extra domains). A value pinned to `portal.kingsbayestate.com.ng` would send every domain to Kingsbay; check this first.
- **Extra domains** map to a site in that nginx map, generated from the registry. Site folders are never symlinked (a symlink makes `--site all` migrate, back up and schedule the same site twice).
- DNS for each tenant domain at Cloudflare → NPM on `webcontrol` → the ESTAVO frontend (same upstream for all tenants). NPM has **one proxy host per tenant domain** (no catch-all) and passes the Host header through unchanged, including on `/socket.io` (realtime resolves the site the same way).
- The Cloudflare real-IP handling already set up for Kingsbay applies to all sites.
- An unknown Host gets a plain 404, never a default tenant.
- **Email:** each tenant domain has its own outgoing Email Account and SPF/DKIM.

## 4. WhatsApp per tenant

- **Per-site settings** (WhatsApp section of Estate Settings, secrets as Password fields): phone_number_id, WABA id, access token, webhook verify token, sender display name; app secret only for a tenant on its own Meta app (tenants on Flexsource's app share its app secret). Nothing about WhatsApp stays site-wide or hard-coded.
- **Phone-number overrides:** each tenant's number gets a phone-number-level alternate callback URL: `https://<tenant-domain>/api/method/estate_ops.whatsapp.webhook`. Meta checks the phone number's alternate URL first, then the WABA's, then the app's default URL. Overrides cover only `messages`, `message_echoes`, `calls`, `consumer_profile` and `messaging_handovers`. Template status, template category, quality and account webhooks always go to the app's default URL.
- **Platform webhook router (app default URL):** the Meta app's default callback moves from Kingsbay's site to a platform endpoint (e.g. `hooks.<platform-domain>`, a small stateless service or a platform site), so Kingsbay is just another tenant and a Kingsbay outage does not affect other tenants. The router:
  - forwards the **raw request body byte for byte** with its `X-Hub-Signature-256` header (no JSON re-serialisation);
  - routes `messages`-type changes by `metadata.phone_number_id` (registry lookup); this catches numbers whose override isn't set yet;
  - routes WABA-level events (template status/category, quality, account alerts), which carry no phone_number_id, by WABA id: fan out to every tenant on that WABA, or handle at platform level for shared generic templates;
  - handles a POST holding several `entry`/`changes` by splitting per tenant.
- **Each site filters per change, not per request:** changes for numbers that aren't its own are logged and skipped, the request still returns 200, so a misrouted event is never processed by the wrong tenant and a tenant's own change in a mixed batch is never dropped.
- **Templates:** Meta templates belong to the WABA, not the number. Rename to a generic set (`estavo_number_confirmation`, `estavo_invoice_issued`, …) with the tenant's display name as a parameter, never at the start or end of the body. Each site maps template keys to names in its own settings (as `wa_template_*` fields do today), so a tenant can also use its own WABA and template names. Rental tenants get their own templates (rent invoice, rent due, tenancy renewal).
- **Cost per tenant:** WhatsApp is billed per message per number; the WhatsApp Status Event log per site gives each tenant's message volume for recharging.
- **Signal** (when built) follows the same per-site pattern.

## 5. Payments per tenant

**Decided 18 Dec (replaces "each tenant has its own gateway account" and decision 12):** every tenant except Kingsbay will most likely share **one Flexsource gateway account**. Kingsbay stays on its own Squad account, with its own key on its own site, unchanged for now.

**Reference prefixes** tell tenants apart:
- **Format**: exactly 3–4 uppercase letters and a hyphen (`DEM-…`). Matching is exact up to the hyphen: `DEM-` never matches `DEMO-`.
- **Unique** per tenant across all hosts.
- **Related to the estate company**: the first letter is the company name's first letter, and every letter appears in order in the company name (KBE: Kingsbay Estate; DEM: Demo Estate; RNT: Rent Portal).
- **Permanent once the tenant has received a payment**: the registry marks the tenant `prefix_locked: true`, and the validator then refuses any change of `short_code` against the committed registry.
- The registry enforces all of this. The prefix is the tenant's `short_code`, which is also the ERPNext company abbreviation.

**Payment router and platform payment service** on `hooks.flexsourceltd.com` (phase 3):
- **The service holds the shared account's secret key; sites never hold it.**
  - A site calls the service, authenticated with its own credential, to start a payment session, verify a payment or request a refund.
  - The service refuses a site that asks for a reference outside its own prefix, and refuses new sessions for a tenant past its licence payment cut-off (section 12.2).
  - **The shared account is Paystack** (decided 18 Dec). Paystack needs no account pool: the pool stays a Squad-only feature on Kingsbay's own site.
- **Webhooks** from the shared account arrive at the service. It verifies the gateway signature, stores the raw event, and forwards it by prefix to the tenant's site as a new request signed by the service. An unknown prefix is kept and reported, never dropped.
- **Every site still rejects foreign prefixes** (logged, 200 returned), whether the event comes through the router or straight to the site.

**Interim settlement** (until a gateway that pays Flexsource and the estate at once is found, see 3a):
- Payments land in Flexsource's account.
- Each estate's site records a payment immediately, against a **"Due from Flexsource (clearing)"** asset account instead of the bank.
- A **payout entry** moves the amount to the estate's bank account when Flexsource pays out. It records the bank reference and date and is entered by the platform admin with an ops command.
- A per-estate **settlement report** shows collected, fees (gateway fees and any platform fee), payouts, and the balance still due from Flexsource. The platform digest lists each estate's balance.

## 6. Remove Kingsbay from the code

Everything Kingsbay-specific becomes per-site configuration or data:
- display name, short code / payment reference prefix (`KBE-` today), branding (logo, colours, portal title), email sender and footer;
- WhatsApp template names and wording (section 4);
- fixtures that create Kingsbay-specific data (gates, Willcrown block, workspace names) move to a **Kingsbay seed** applied only to that site; fixtures keep only generic roles, permissions, workspaces and print formats. Check that generic fixtures don't overwrite Kingsbay-customised records on the next migrate. Removing a fixture does not delete records already created on Kingsbay's site;
- hard-coded domain `portal.kingsbayestate.com.ng` anywhere in code or templates → the site's own URL;
- CI image names and tags: this repo must never publish over `estate_ops` images (Actions stays disabled until the workflows have their own image name).

**The release is generic; a site's identity comes only from that site.** Customer-facing pages come first.
- Nothing tenant-specific in shared assets (`public/`, bundled JS/CSS, templates, images): every site serves the same `/assets`. Anything that names the estate is rendered per request from the site, for example the web app manifest, which moves from `/assets/.../manifest.json` to a per-site route.
- Per-site branding in Estate Settings: estate name, logo, favicon, colours, portal title, login-page text, email sender and footer, manifest name, page title and meta description, and the estate's WhatsApp number shown to people. Logos and favicons are files uploaded on the site, not image files in the app.
- A new tenant gets a neutral ESTAVO default that shows its own name (the Company name). Nothing ever falls back to Kingsbay.
- Kingsbay's logo, colours and wording move to the Kingsbay seed, so its site looks the same after the release.
- Surfaces to cover: sign-in, sign-up, password reset, the portal, pay pages and pay links, the gate key page and other guest pages, 404 and error pages, print formats, emails, WhatsApp templates and free-text messages.

Acceptance test: a fresh site provisioned from the registry contains no occurrence of "Kingsbay", "KBE" or "Willcrown" in its UI, messages, documents or settings. In CI, the test also fetches the rendered sign-in, password-reset, portal and guest pages (pay link, issue link, notice link, gate) and **every file under `/assets`** through the site's own Host, and fails on any of the three words.

## 7. Tenant types, modules and services

- `tenant_type` = **estate** (today's features: units, occupants, access codes, gate, levies, move-in/out) or **rental** (rent billing: properties, tenancies, rent periods, deposits, service charge, renewals; spec to follow).
- Rent billing is built as a module of the same ESTAVO app, not a fork, so fixes reach every tenant.
- Shared by every tenant type: billing engine, payments (Squad/Paystack), WhatsApp and email notices, portal login, announcements, logs and retention.

### 7.1 Services & modules switches (Estate Settings, per site)

Estate Settings gets a **Services & modules** section. The tenant type sets the defaults when the site is provisioned (from the registry). An Estate Administrator (section 13) can switch a service on or off per site afterwards, **but only among the services the tenant is entitled to** (section 7.3). An unentitled service is not shown at all.

**A switch that is off is off everywhere:**
- hidden in desk (workspaces, sidebar, number cards, reports, list views via role/permission and workspace filtering) and in the portal (pages, menu items, home screen, pay options, issue categories);
- not charged: the billing jobs raise no line or invoice for it, and it is left out of every monthly total, "covers you to", pay-ahead and reminder;
- no notices: no WhatsApp, email or digest about it; WhatsApp commands for it answer as unknown commands;
- its whitelisted and guest endpoints refuse with a plain error (for example the gate key endpoint `estate_ops.gate.redeem_key`), and its scheduled jobs return at once;
- **switching off keeps the data**: nothing is deleted or cancelled, existing invoices stay as they are, and switching back on resumes from the next run (no back-billing).

One function, `service_enabled(company, code)`, answers every check: entitled (7.3) **and** switched on; there are no scattered per-feature flags. The existing `lawma_enabled` switch becomes the first user of it.

| Code name | What it covers | Default: estate | Default: rental |
|---|---|---|---|
| `access_codes` | Access codes, gate page and guard keys, gate sessions and exit checks, QR, check-in notices, access holds, the Access Code Service charge, the CODE/CODES/CODES REPORT commands, gate reports | on | off |
| `garbage_collection` | The pass-through waste fee (today: LAWMA): its invoice, liability account, defaulter list and reminders | on | off |
| `levies` | Levy Runs | on | on |
| `fines` | Infractions and fines | on | off |
| `move_out` and `ownership_change` | The move-out and change-of-ownership workflows | on | off |
| `short_let` | Short-let units | on | off |

Proposed later switches, as **recurring services** of the same kind as garbage collection (a code name, a display label, an Item, an income or pass-through account, its own invoice or part of the monthly one, and whether it counts toward suspension). These are configuration of one generic model, not new code for each:
- `service_charge`: estates and rentals (on by default for rental);
- `security_levy`: a recurring monthly security charge (one-off security levies stay Levy Runs);
- `power` (power/diesel) and `water`: flat-rate monthly first. Metered billing (meter readings, tariffs) is a separate module and not a switch.

**Turning `access_codes` off on a site that has active codes** needs a confirmation that names how many codes are active. Those codes are then expired (kept, status Expired, with the reason recorded) so no gate accepts them. Open question for Gabriel: what a Unit Suspension withdraws on a site without access codes (today, suspension means the unit's access codes stop working).

### 7.2 Garbage collection replaces LAWMA

LAWMA becomes the generic service `garbage_collection`, with a per-site **display label** (default "Garbage collection fee"). Every user-facing text uses the label: invoices, the pay page ("Pay {label} only"), WhatsApp and email wording, reports, workspace cards and the issue category.

**Kingsbay's site keeps its current label ("LAWMA") and its existing invoices unchanged:**
- The stored `charge_kind` stays `LAWMA` on Kingsbay. One mapping, `service_of(charge_kind)`, treats it as `garbage_collection`; new sites store `Garbage collection`. No existing invoice is rewritten.
- The Item `LAWMA Fee` and the account `LAWMA Fees Payable` are kept on Kingsbay. New sites get `{label}` and `{label} Payable`.
- The `LAWMA Defaulter` DocType becomes a generic `Service Defaulter` with a `service` field. Kingsbay's rows are carried over by a patch that keeps every record. **Decision for Gabriel:** rename it with that patch, or keep the old DocType on Kingsbay only.
- The `LAWMA Defaulters` and `Income Excluding LAWMA` reports become "{label} defaulters" and "Income excluding pass-through services".
- The WhatsApp template `kingsbay_lawma_reminder` becomes `estavo_service_reminder`, with the label as a parameter (section 4). Kingsbay keeps its approved template until the generic set is approved.
- A workspace link currently hard-codes the account `LAWMA Fees Payable - KE` (Kingsbay's company abbreviation). It must be built per site.

### 7.3 Features and entitlements (rule for every future feature)

- **One release for everyone, off by default.** New features ship to every tenant in the same release but are disabled by default. Each feature is declared once in code (`estate_ops/features.py`): a key, a description, and the release it came in (for example `estavo-16-2027-01-15a`).
- **Only ESTAVO Master enables or disables a feature for a tenant**, with an ops command (`ops/features.py enable <tenant> <key>` / `disable`).
  - The result is a signed **entitlements** document: the same Ed25519 key, storage in `site_config.json` and verification as the licence (12.1).
  - Every change is logged in the registry (`entitlements:` history).
  - Tenant users, Estate Administrators included, cannot change it. They see the granted features on the read-only Subscription page (section 13).
  - A missing or invalid entitlements document means only the grandfathered baseline (below), and Flexsource is alerted.
- **Disabled means absent**: hidden in desk, portal and menus; its scheduled jobs and notices are off; its endpoints refuse. Migrations still run on every site, so the schema is the same everywhere. One check, `feature_enabled(key)`, backs every guard.
- **Enabling** may run a one-off setup for that site (an idempotent `on_enable` hook: records, roles, workspace cards). **Disabling keeps the data.**
- **Bug and security fixes are never flagged**: they reach every site in the release.
- **Grandfathering**: everything a tenant uses today is entitled and enabled, through a one-off migration that writes each existing tenant's first entitlements document. Kingsbay keeps everything it has now.
- **Two layers**:
  - the platform admin sets **entitlements**, meaning which features and services a tenant may use;
  - within those, the estate's Estate Administrator switches **entitled services** on and off for day-to-day operation (7.1);
  - the estate can never enable anything it is not entitled to;
  - features that are not services (for example a new report or workflow) have no estate switch: entitled means on.
- **Tests**:
  - a new feature is off on every site after the release;
  - a tenant admin cannot enable it through desk, the REST API or a database edit;
  - enabling makes it work on that site only;
  - disable then re-enable keeps its data;
  - an estate switch cannot turn on an unentitled service;
  - a forged entitlements document is rejected.

## 8. Operations

- **Releases:** one image for all tenants. Migrate **site by site**: maintenance mode on, pre-migrate backup, `bench --site <site> migrate`, smoke check, maintenance off, next site. A failure stops the rollout and leaves the remaining sites on the old release; it is reported with the site's backup as the rollback point.
- **Backups:** per site (`bench --site <site> backup --with-files`, including `site_config.json`) to `r2:<bucket>/<tenant>/…`, same retention, same age key. The encryption key of each site is also recorded off-server; without it Password fields (WhatsApp tokens, gateway keys) can't be recovered. Scheduled for every **active tenant site**, never the test site.
- **Restore test** (S-3) per tenant before that tenant goes live.
- **Monitoring and digests:** failed-send digest, error digest and retention per site, sent to that tenant's Estate Administrators and to Flexsource.
- **Capacity:** measure RAM/DB per site on billing-main; each extra site adds a database and scheduler load, not a new set of containers. Background workers and queues are shared across sites, so also watch queue depth per site (one tenant's large billing run can delay another's notices).

## 9. Environments, repos and sequencing

- **billing-main (10.100.56.12)** is the multi-tenant development and staging host. Kingsbay's production on docker-server is not touched while this is built.
- The existing `erpnext-*` stack on billing-main (image `flexsource/erpnext-rental:16`) is inventoried and then removed, with Gabriel's OK. **No backup is kept.**
- billing-main also runs production services (GenieACS, LibreNMS, Gitea, Invoice Ninja, the Flexsource website, walled garden, dnsmasq, Twingate, trading bot). Claude Code there may only touch the ESTAVO stack (`~/.claude/CLAUDE.md` and the managed deny rules on that host).
- **Repos:** work happens in `estavo-platform` on `feature/*` branches; Gabriel merges to its `main`. `estate_ops` is the `upstream` remote, fetch-only. After each Kingsbay release batch: `git fetch upstream && git merge upstream/main` into `estavo-platform`'s `main` (merge, never rebase a published `main`).
- Staging tenants: a copy-free Kingsbay-like demo tenant (seeded test data, no real residents) and the rental tenant.
- **Sequencing:** Kingsbay's batches 2 and 3 continue in `estate_ops` as planned; the multi-tenant release goes to docker-server only after Kingsbay's go-live has settled, unless Gabriel decides otherwise. Kingsbay keeps its site, data and domain.
- **End state:** once the multi-tenant release ships, Kingsbay production builds from `estavo-platform`, `estate_ops` is archived and syncing stops. Two live codebases would mean every fix made twice.

## 10. Decisions for Gabriel

1. Confirm sequencing and end state (section 9).
2. Rental tenant: domain **decided** (`rent-portal.flexsourceltd.com`, short code RNT); still open: its WhatsApp number (in Flexsource's Meta business account or the client's own) and payment gateway.
3. Payment accounts (section 5): **changed 18 Dec**: all tenants except Kingsbay share one Flexsource gateway account, told apart by prefix, through the router and platform payment service; Kingsbay stays on its own Squad account. The Flexsource account is on **Paystack** (decided 18 Dec).
4. Generic template wording (section 4): approve the renamed template set before submission to Meta.
5. Where the tenant registry and multi-tenant ops scripts live (section 2): **decided 18 Dec**: `ops/` in this repo (`ops/tenants/*.yaml`, `ops/provision_tenant.sh`).
6. Platform webhook domain for the Meta app's default callback (section 4): **decided 18 Dec**: `hooks.flexsourceltd.com`.
7. Garbage collection (section 7.2): rename the `LAWMA Defaulter` DocType to a generic `Service Defaulter` (a patch keeps every Kingsbay row), or keep it on Kingsbay only.
8. Access codes off (section 7.1): what a Unit Suspension withdraws on a site without access codes.
9. Licensing (section 12): **decided 18 Dec**: a missing or invalid licence alerts Flexsource and starts the grace period, and does not go straight to hold. The enforcing release waits until Kingsbay has a licence.
10. Hold (12.2): **decided 18 Dec**: invoices keep being raised silently, and the platform admin can record cash and transfer payments.
11. Resident-paid (12.3): **decided 18 Dec**: the fee basis is a per-charge setting, with pass-through charges excluded by default; a fee is unpaid N days after the due date (configurable, default 14).
12. Resident-paid on Paystack (12.4): **decided 18 Dec**: a platform service holds the gateway key. Merchant of record is pending Gabriel's legal and Paystack check; phase 3a is parked until then.
13. Rental tenant at go-live (section 11): **decided 18 Dec**: the part of phase 5 that sets rental defaults and hides estate modules (access codes, gates, fines, move-out) comes before go-live, as phase 5r. WhatsApp is email-only at launch; Gabriel confirms with the client whether phase 2 must come earlier.
14. Account model (section 13): **decided 18 Dec**: ESTAVO Master acts through the control plane only; Administrator logins are refused on tenant domains; tenant staff get the new Estate Administrator role, not System Manager.

## 11. Phases and estimates

Working days of build and test, per phase. Each phase is reported before the next starts. **Order (decided 18 Dec): 0 → 1 → 1a → 1b → 3 → 4 (customer-facing first) → 5r → 6 → 7 → rental go-live, then 2, 5 and 3a.**

| Order | # | Phase | Estimate |
|---|---|---|---|
| 1 | 0 | CI guard: this repo publishes only to `ghcr.io/traderg47/estavo-platform` (done) | 0.5 d |
| 2 | 1 | Registry and provisioning: `ops/tenants/*.yaml` with checks (prefix rules included), the `estavo` stack with routing by Host and a 404 for unknown hosts, `provision_tenant.sh` (random Administrator password in `~/estavo-stack/secrets`), the domain map generator, the two staging sites; Frappe v16.67.0 / ERPNext v16.64.0 and a click-through of desk and portal | 3–4 d |
| 3 | 1a | **Licensing, company-paid** (section 12.1–12.2): signed licence and `ops/license.py` (issue, renew, show, apply), registry log, verification; a missing or invalid licence alerts Flexsource and starts grace; demo banner and warnings at 30/14/7/1 days; payment cut-off at E − 7; grace of 1–4 weeks; hold with the platform texts and silent invoicing; record-only webhooks; gate manual verification; scheduler and notice guard; platform digest; licences for existing tenants before the release; tests (12.5) | 8–10 d |
| 4 | 1b | **Accounts and roles** (section 13): the Estate Administrator role across the 108 code references, 35 DocTypes, 19 reports, JS checks, fixtures and ERPNext DocTypes; guarded user creation and role ceiling; Administrator login refused on tenant domains; first Estate Administrator at provisioning; control-plane commands (`ops/tenant.py record-payment`, `create-estate-admin`, `export`); read-only Subscription page; Kingsbay seed and patch moving its admins; `check_stack.sh` without Administrator over HTTP; tests | 9–12 d |
| 5 | 3 | **Payments on the shared Flexsource Paystack account** (section 5): prefix lock after the first payment; the hooks service itself (domain, TLS, deployment) with the **payment router** by prefix and the **platform payment service** holding the key (start, verify, refund; licence cut-off); sites calling the service instead of Paystack and still rejecting foreign prefixes; "Due from Flexsource (clearing)", payout entries by ops command and the per-estate settlement report; Kingsbay unchanged on its own Squad account; tests | 8–11 d |
| 6 | 4 | Remove Kingsbay from the code (section 6), customer-facing surfaces first: per-site branding settings and neutral ESTAVO defaults, per-site manifest, links built from the site's own URL, wording and the estate WhatsApp number from settings; the Kingsbay seed (branding, gates, Willcrown, prices, workspace); the page and `/assets` scan in CI | 8–10 d |
| 7 | 5r | **Rental defaults, brought forward from phase 5**: the `service_enabled` framework; for rental tenants, access codes, gates, fines and move-out hidden in desk, portal and menus, their endpoints refusing and jobs skipping; rental defaults at provisioning; tests | 5–7 d |
| 8 | 6 | Per-site backups and operations | 2–3 d |
| 9 | 7 | Staging tenants: seeded demo estate (no real residents) and the rental tenant | 1–2 d |
| 10 | 2 | WhatsApp per tenant: per-site settings, a check on each change's number, the WhatsApp router on the hooks service built in phase 3, phone-number overrides, `estavo_*` templates. The rental tenant is email-only until then. | 4–6 d |
| 11 | 5 | **The rest of module and service switches, features and entitlements** (sections 7.1–7.3): the signed entitlements document and `ops/features.py` (same signing as 1a), feature declarations and `feature_enabled` guards, `on_enable` hooks and grandfathering; the estate-side switches within entitlements; `access_codes` switchable on estates (confirmation when codes are active); `garbage_collection` replacing LAWMA (Kingsbay unchanged); levies, fines, move-out, ownership change and short-let switches; recurring-service model; tests | 9–12 d |
| 12 | 3a | Technology Service Fee, resident-paid (section 12.3): **parked** until Gabriel confirms a gateway and the merchant-of-record question; estimate from 12.4 | 13–17 d |

Total: about 71–95 working days in all, or 58–78 without the parked phase 3a.
- Phase 1b (9–12 d) is new.
- Phase 3 is 8–11 d now that the shared account is on Paystack (no shared account pool).
- Phase 5r (5–7 d) is carved out of phase 5, which drops to 9–12 d.

**When the rental tenant could go live**: after phase 7 in this order, about 42–56 working days from Monday 21 Dec 2026. That is **between 19 February and 15 March 2027**, counting Nigerian public holidays (25 and 28 Dec, 1 Jan, and Eid al-Fitr around 10–11 Mar 2027) but no waiting between phases for review. It also needs:
- the DNS and NPM entries;
- Flexsource's Paystack account, with test keys before phase 3 testing and live keys before go-live;
- the `hooks.flexsourceltd.com` DNS record.

WhatsApp is email-only at launch (decision 13).

## 12. Licensing and subscription

Every tenant runs under exactly one of two methods, set only by ESTAVO Master (section 13) with an ops command on the server. The method and its terms are in a **signed licence**. Tenant users, Estate Administrators included, can neither change it nor see its raw contents. They see only the read-only Subscription page (section 13). Switching a tenant between methods is a new licence with an effective date. Phases 1a and 3a (section 11).

### 12.1 The signed licence (both methods)

- **Issued by** `ops/license.py`, for example `issue <tenant> --method company --mode term --years 2 --grace-weeks 2`, `issue <tenant> --method company --mode demo --months 1`, `issue <tenant> --method resident --fee-percent 5` (or `--fee-fixed 1500`), `renew <tenant> --years 1`, `show <tenant>`. It refuses a tenant that is not in the registry.
- **Contents**: tenant id, site name and short code (so a licence cannot be copied to another site), serial number, method, mode, start, expiry (none for perpetual and for resident-paid), grace in whole weeks, the fee terms for resident-paid, issue time, issuer and the signing key id.
- **Signature**: Ed25519 (the `cryptography` package already in the image). The private key is kept off every site: on the ops host at `~/.config/estavo/licence/` (mode 600), outside `~/estavo-stack` and every container mount, never in git. Gabriel keeps an offline backup. The public keys (by key id, to allow rotation) ship in the release.
- **Stored** in the site's `site_config.json` (written with `bench set-config`), not in the database and not in any DocType. A database edit cannot touch it, and an edited or copied licence fails the signature or the site check.
- **Verified** on every request (cached per site for a few minutes and cleared when a licence is issued).
- **A missing, forged, edited or foreign licence** (decided 18 Dec) alerts Flexsource at once and **starts the grace period**; it does not go straight to hold.
  - The moment it was first seen is recorded in `site_config.json`, which tenant users cannot reach, so the grace period can't be restarted.
  - The grace length is the last valid licence's, or 1 week when the site never had one.
  - From that moment the site is treated as past expiry: online payment stops (the cut-off), warnings show, and hold follows when grace ends. A valid licence ends it at once.
  - An expired licence follows the normal schedule (12.2).
- The release that brings enforcement is deployed only after every existing tenant, Kingsbay first, has a licence. `provision_tenant.sh` refuses to finish a site without one (staging sites get a demo licence).
- **Logged in the registry**: each issue or renewal adds an entry to `licences:` in `ops/tenants/<id>.yaml` (serial, method, mode, start, expiry, grace, fee terms, issued at, issuer, SHA-256 of the licence). It is committed, so git holds the audit trail. The registry validator gains these fields.
- **Tenants on other hosts** (Kingsbay on docker-server): `issue` writes the signed licence file, and `apply` installs it on that host's site.

### 12.2 Method 1: company-paid licence

- **Modes**: demo (1, 2 or 3 months, full features, a permanent "Demo until <date>" banner in desk); term (1 to 5 whole years); perpetual (never expires, and none of the dates below apply). Demo to term keeps the same site and data: only the licence changes.
- **Grace**: set per licence, whole weeks, at least 1 and at most 4.
- **Timeline**, with E the expiry and G the grace:

| When | What happens |
|---|---|
| E − 30, 14, 7 and 1 days | A notice to the tenant's Estate Administrators (email, and WhatsApp through a generic platform template), a desk banner from E − 30, and a line in the platform digest |
| E − 7 days | **Payment cut-off**: no new payment sessions (the site and, on the shared account, the platform payment service both refuse them), and pay links and pay pages say online payment is unavailable. Webhooks are still recorded for sessions started before the cut-off. The E − 7 notice says so. |
| E to E + G | Grace: warnings only; everything else works except online payment |
| After E + G | **Hold**, until a new licence is issued |

- **Hold**:
  - **Desk and admin users** see the fixed platform text "ESTAVO licence expired. Contact Flexsource for ESTAVO renewal."
  - **Residents on the portal and guest pages** see "This service is temporarily unavailable. Please contact your estate management."
  - Both texts are platform-level: not settings, not translatable by the tenant, and not overridable by branding (section 6).
  - Whitelisted and guest endpoints refuse, and so does the realtime (socket.io) connection.
  - Billing keeps raising invoices silently (no notices), so dues stay right.
  - Every tenant user is locked out, Estate Administrators included (section 13). Cash and transfer payments are recorded by ESTAVO Master through the control plane (`ops/tenant.py record-payment`), never through a tenant login.
  - Every other scheduled job stops, with each `estate_ops` job checking through one licence guard. All notices stop: WhatsApp, email and the Frappe email queue.
  - **Exceptions**:
    - Payment webhooks are verified and recorded, with no notices, so no money goes unrecorded. Every verified webhook is already stored raw today.
    - The gate falls back to **manual verification**: the guard page and the gate endpoints answer "manual verification", codes are not validated, and every entry is logged as manual.
  - All data is kept. Issuing a new licence restores everything at once: the cache is cleared, payment sessions reopen and schedulers resume.
- **Renewal** is manual, through the ops command only.
- **Data export after expiry** is an ops command only (`ops/tenant.py export`, a paid service, section 13). There is no self-service export during hold or after it.
- **Platform digest** (new): a daily job on the ops host reads every tenant's licence state and sends Flexsource one line per tenant that is within 30 days of expiry, in its payment cut-off, in grace or on hold. The digest in the app today is a per-site WhatsApp failure digest, not this.

### 12.3 Method 2: resident-paid (Technology Service Fee)

**Parked (18 Dec)**: phase 3a waits while Gabriel looks for a gateway that pays Flexsource and the estate at once, and checks the merchant-of-record question. Meanwhile the shared account and interim settlement of section 5 apply. **Kingsbay stays company-paid and on Squad.**


- ESTAVO is always on for the estate. The licence has no expiry; the platform can still suspend a tenant through the registry status.
- **Invoice line**: every invoice for estate services carries one line, "Technology Service Fee". It is either a percentage of the estate contribution or a fixed sum per invoice, set in the signed licence, so the tenant cannot change it. Whether a charge counts in the fee basis is a per-charge setting. Pass-through charges (garbage collection, section 7.2) are excluded by default (decided 18 Dec).
- **Split at collection, Paystack only**:
  - Flexsource's Paystack integration is the main account, and the estate is a **subaccount** (its settlement bank account) under it.
  - Each transaction is initialised with `subaccount`, `transaction_charge` = the fee settled by this payment plus the payer's gateway surcharge (the payer already pays the gateway fee on top, `payments/fees.py`), and `bearer=account`. Flexsource then nets exactly the fee, and the estate gets the rest.
  - A payment that settles only fee (fee first, below) goes without a subaccount, all of it to Flexsource.
- **Accounting**, both legs:
  - The fee line credits a liability, "Technology Service Fee Payable – Flexsource", not estate income, the way LAWMA is a pass-through today.
  - A split payment clears that liability against the fee Flexsource received at the gateway. The estate's share is received as now.
- **Outside the gateway** (cash, bank transfer recorded by staff): the fee stays owed by the estate to Flexsource. A monthly statement per tenant lists fees collected offline and refund adjustments, and the platform digest totals them.
- **Part-payments**: the fee is settled first. ERPNext allocates payments to invoices, not to lines, so ESTAVO tracks how much fee each invoice has settled (a field on the invoice) and computes `transaction_charge` from it.
- **Unpaid fee**: a fee still outstanding N days after its invoice's due date. N is configurable in the signed licence, default 14 (decided 18 Dec). The resident then loses portal self-service and notices, but **not** access codes. This is separate from the unit suspension rules.
- **Refunds reverse both legs** in ESTAVO's books. Today the app stores Paystack `refund.*` events but does not act on them, so gateway refund handling is new work in this phase.

### 12.4 What the gateway APIs say against this (check before phase 3a)

Paystack's documentation pages refused automated reads (403). What follows comes from Paystack's public OpenAPI spec (github.com/PaystackHQ/openapi, last updated 2022) and Squad's documentation pages that loaded. Confirm each point with Paystack and Squad before building.

1. **A resident-paid estate cannot use its own Paystack account.** A Paystack subaccount is a business name and a bank account under the main integration, not a separate merchant. The transaction lives on Flexsource's integration, so Flexsource is the merchant of record: its name on the payer's statement, its balance for disputes and chargebacks, its KYC and terms covering the estate's collections. Collecting for third parties may need Paystack's approval. This overrides decision 3 (own gateway account) for resident-paid tenants.
2. **One webhook URL per Paystack integration.** All resident-paid tenants' events reach the same URL, so they need a router, which decision 3 ruled out. It can sit on `hooks.flexsourceltd.com` beside the WhatsApp router (phase 2) and dispatch by reference prefix (phase 3).
3. **Flexsource's secret key on every site.** To initialise split transactions, a site would hold Flexsource's Paystack secret key, which can read, refund and transfer across every resident-paid tenant. **Decided 18 Dec:** sites never hold it. The platform payment service holds it; it is now built in phase 3 for the shared account (section 5).
4. **Refunds have one amount and no per-leg control.** The refund call takes the transaction and an amount, and nothing says which leg is debited. The docs page that may say it was unreadable. If Paystack debits Flexsource's balance for the whole refund, the estate's share goes on the monthly statement as owed to Flexsource. ESTAVO's books reverse both legs either way.
5. **`transaction_charge` is a flat amount per transaction.** A percentage fee is fine because ESTAVO computes the amount per payment. It is undocumented whether a charge equal to the whole amount (subaccount gets 0) is accepted, so fee-only payments skip the subaccount (section 12.3).
6. **Squad: no split at collection is documented.** Squad's sub-merchants are separate merchants with their own settlement accounts under an aggregator, with no per-transaction share. Its virtual accounts settle to one account. Its Initiate Payment page was unreadable. So resident-paid tenants use Paystack only, unless Squad confirms a split in writing. Kingsbay is on Squad, so moving Kingsbay to resident-paid also means moving it to Paystack.

### 12.5 Tests

- **Licence:**
  - demo expiry;
  - term expiry: cut-off at E − 7, grace, then hold, with each grace length from 1 to 4 weeks;
  - perpetual never expires;
  - a forged, edited, missing or copied licence is rejected and the site goes on hold;
  - an Estate Administrator cannot change the licence or the features through desk, the REST API or a database edit;
  - a tenant user, Estate Administrator included, is locked out during hold, and a payment recorded through `ops/tenant.py record-payment` during hold is posted;
  - renewal restores service;
  - a payment webhook for a session started before the cut-off is recorded during grace and during hold, with no notice;
  - no new session after the cut-off;
  - the gate answers "manual verification" on hold;
  - the hold texts are exact and the same on every site;
  - the warnings go out at 30, 14, 7 and 1 days, once each.
- **Technology Service Fee:**
  - the fee line as a percentage and as a fixed sum;
  - `transaction_charge` and the subaccount on initialise, with the surcharge included;
  - a fee-only payment goes without a subaccount;
  - part-payment settles the fee first;
  - an offline payment leaves the fee owed and appears on the monthly statement;
  - an unpaid fee withdraws self-service and notices but keeps access codes;
  - a refund reverses both legs;
  - a site never holds Flexsource's secret key.

## 13. Accounts and roles (decided 18 Dec)

Three kinds of account. This replaces "Administrator exempt from hold".

- **ESTAVO Master**: the platform account. It creates and configures tenants, issues licences, grants features, records payments during hold and exports data.
  - It **never logs in through a tenant domain**.
  - For now it acts through ops commands on the server: `provision_tenant.sh`, `ops/license.py`, `ops/features.py`, and `ops/tenant.py` (`record-payment`, `payout`, `export`, `create-estate-admin`).
  - Later it moves to a **Master console** on its own domain, reachable only through Twingate.
  - Actions inside a tenant, for example recording a payment during hold, run through this control plane as server-side bench commands. They are logged on the site and in the registry, never done through a tenant login.
- **Frappe's built-in Administrator** on each site:
  - Its random password is created at provisioning and stored only in `~/estavo-stack/secrets/sites/<site>.admin` (mode 600, never printed). `provision_tenant.sh` already does this.
  - **Interactive login as Administrator is refused on every tenant domain**, with the same response as an unknown user. That covers password login, login links and password reset, and API keys on the Administrator user are refused too.
  - It works only from `bench console` / `bench execute` on the server.
  - So `ops/check_stack.sh` stops logging in as Administrator over HTTP. It checks with a test Estate Administrator user instead, and checks the company with a bench command.
- **Estate Administrator**: a new custom role for the tenant's top admin.
  - It has full estate operations: units, residents, billing, payments, access, notices, reports, staff accounts.
  - It is **not System Manager**: no System Settings, Role Permissions, Customize Form, Server or Client Scripts, Website or Print settings that are platform-level, and no granting a role it doesn't hold. A new-user and role-change guard keeps every role it assigns at or below its own.
  - Provisioning creates the **first Estate Administrator user** from the registry (a new `first_admin` email field, with the password set by an emailed link).
  - No tenant user gets System Manager.
  - The hold applies to Estate Administrators like every tenant user.
- **Kingsbay's existing admins** move to Estate Administrator through the Kingsbay seed and a patch.
  - **Audit (18 Dec, read-only)**: today's code relies on System Manager in 108 places across 58 Python files. System Manager also has permissions on 35 of the app's 52 DocTypes, on 19 reports, in 19 JavaScript checks, and in the `custom_docperm`, `custom_role`, `report` and `workspace` fixtures.
  - Each of these becomes "System Manager or Estate Administrator" through one helper (`is_estate_admin()`) and matching DocPerms. ERPNext's own DocTypes (Customer, Sales Invoice, Payment Entry, Journal Entry, Company settings) get Estate Administrator permissions through fixtures.
  - Creating staff users is System Manager only in Frappe by default, so the User DocType gets a guarded Estate Administrator permission.
  - Before the patch runs on Kingsbay, Gabriel lists what Kingsbay's admins actually do in desk; anything that still needs System Manager is either granted to Estate Administrator or moved to the control plane.
- **Tenant UI, the Subscription page** (read-only, for Estate Administrators): licence mode, expiry, grace or hold status, payment cut-off date, and the granted features and services. Estate Administrators can switch only granted services on or off (7.1, 7.3).
- **Tests**:
  - Administrator login is refused on tenant domains (password, login link, reset, API key), with the same response as an unknown user;
  - Administrator still works from bench;
  - an Estate Administrator cannot reach System Settings, Role Permissions, Customize Form or Server Scripts, and cannot grant System Manager or Estate Administrator to a user above its reach;
  - an Estate Administrator cannot change the licence or features;
  - an Estate Administrator is locked out during hold;
  - an Estate Administrator can do every estate operation in a scripted walk-through of the main desk pages;
  - provisioning creates exactly one first Estate Administrator.
