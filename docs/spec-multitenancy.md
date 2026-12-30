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
    - The request reaches estavo-hooks through Cloudflare and NPM (proxied, decision 4). On a request from NPM's own address (`ESTAVO_NPM_ADDRESS`), `CF-Connecting-IP` is the source. It can be trusted because the webcontrol VPS firewall admits only Cloudflare's ranges to NPM, so every request NPM forwards came through Cloudflare. Any other peer is judged by its own address; a request from NPM without the header is judged as NPM's address. Either way a forged header gets the 404.
    - The proxy host has no Advanced config and no access list; Bot Fight Mode is off (Free plan), so no Cloudflare rule is needed. The VPS firewall's Cloudflare ranges are checked yearly against `ops/cloudflare_ranges.txt` (`ops/cloudflare_ranges.py check`): `docs/npm-cloudflare-hooks.md`.
  - The public listener is published on `10.100.56.12` at a free port chosen with `ss -tlnp` when it is built. It is the NPM target for `hooks.flexsourceltd.com` only.
- **Internal API**: start, verify and refund payments, and routing by prefix and by WhatsApp number.
  - It is reachable **only on the `estavo` Docker network, with no published port**.
  - Each site authenticates with its own credential.
  - The service refuses a reference outside the calling site's prefix, and no longer refuses new sessions on the licence (Gabriel, 26 Dec: a licence never closes residents' payment, 9.2).
- **It alone holds the Paystack secret key**, mounted from `~/estavo-stack/secrets/hooks/` into this container only. Sites never hold it.
  - **Paystack's secret-key IP whitelisting** is enabled for billing-main's public IP, so the key works only from this host's egress address. Gabriel sets this in the Paystack dashboard. If the egress IP changes, every Paystack call fails until the whitelist is updated; the hooks health check reports it.
- **Platform ledger**: estavo-hooks keeps its own small append-only store (a database volume of its own, not a tenant site). It records Flexsource's share and Paystack's fee for every payment, the subaccount and DVA map per tenant, and the raw events.
- **Forwarding**: a verified event is stored raw, then forwarded to the tenant's site over the internal network (the frontend, with the site's Host) as a request signed by estavo-hooks. An event for an unknown prefix or number is kept and reported, never dropped.

### 4.2 The Master console: the platform control plane (Gabriel, 19 Dec; design mine)
- **What it is**: a Frappe site of its own on the same bench, `master.admin.flexsource.internal`, running the same app with its `console` module switched on by site config (`estavo_console`). It's off on every tenant site.
  - It is reachable **only on the admin channel** (4.3): no public DNS record, no NPM host, no Twingate. This replaces the Twingate design of 18 Dec.
  - It is also the **central operator identity** (4.4).
- **All module code stays in the one app.** The console is where every module is configured and assigned to a client:
  1. the **catalogue** (the modules and their settings, declared in code, phase 5);
  2. the **per-client configuration** chosen in the console;
  3. the **signed entitlement/config** (the phase 5 format, signed by the ops runner below);
  4. the **site verifies and applies it**. A site never takes configuration it can't verify.
- **Areas**:
  - clients (the registry);
  - modules (catalogue and assignment);
  - payments (environment, subaccount and payee, fee mode);
  - WhatsApp (assign, transfer, release);
  - licences;
  - health (containers, estavo-hooks, scheduler, backups);
  - the platform ledger and fees;
  - the Master Action Log across clients;
  - **Open**: SSO into the client as its Master (4.4).
- **It wraps the `ops/` commands**; the CLI stays as the fallback.
  - The console container holds **no keys** and has **no Docker socket**.
  - Actions go to an **ops runner** on the host: a small service run as the ops user, on a Unix socket mounted into the console container. It takes only an allow-list of named actions with typed arguments (no shell) and runs the matching `ops/` command, which opens its own key as today (the licence key only through `ops/license.py`).
  - Health comes from a file that a host timer writes every minute (container states, disk, the age of the last backup, estavo-hooks' status); the console mounts it read-only.
- **Every action** shows what it will do and needs confirmation. It is logged (console log, `master-actions.jsonl`, and the site's Master Action Log when it touches a site), and **refused if it breaks a rule**: the registry checks, the licence rules (a customer licence needs who asked), and test/live.
- **v1**: read-only, plus Open. **v2**: the actions.
- Until v2, ESTAVO Master works through the `ops/` commands on the server (section 10).

### 4.3 The admin channel (Gabriel, 19 Dec; design mine; built 20 Dec, set-up steps in [`docs/admin-channel.md`](admin-channel.md))
ESTAVO Master and Flexsource's own administration reach the sites **only through a private admin channel**: a separate port on billing-main, never behind NPM or Cloudflare, never through Twingate.

- **Where**: `10.100.56.12:8044` (`ESTAVO_ADMIN_BIND=10.100.56.12`, `ESTAVO_ADMIN_PORT=8044`), HTTPS only. Compose refuses to start the admin frontend without an explicit bind address, so it can never listen on 0.0.0.0.
  - Gabriel's firewall at 10.100.56.1 admits only his chosen hosts to 8044; NPM's 100.67.133.46 gets 8042–8043 only.
  - Hosts on the same 10.100.56.0/24 segment reach billing-main without passing that firewall. The channel does not rely on the network alone: TLS, the channel secret and the Master's signed links still apply to them.
- **A separate admin frontend** (`frontend-admin`, the same image's nginx with its own configuration), listening only there. It routes `<tenant-id>.admin.flexsource.internal` to the tenant's site (a map generated from the registry, like the public one) and sends everything else a 404. The future Master console is served there too (`master.admin.flexsource.internal`).
- **Names**: `.internal` is reserved for private networks. One dnsmasq line on Gabriel's resolver covers every tenant: `address=/admin.flexsource.internal/10.100.56.12`. Or hosts entries on each admin machine, which `ops/stack.sh admin-hosts` prints from the registry. Nothing on billing-main's dnsmasq is touched.
- **The channel header**: the admin frontend sets `X-Estavo-Channel: <secret>`.
  - The secret is a random 256-bit value in `~/estavo-stack/secrets/admin-channel` (mode 600). It is mounted only into `frontend-admin` and the Frappe containers, and never printed.
  - The public frontend (8042) always clears the header on every location, websocket included. estavo-hooks (8043) never passes a client's headers on: its forward to a site is a new request.
  - Frappe treats a request as admin-channel only when the header matches the secret (constant-time compare). A missing or wrong value is a public request, and a wrong value is also logged.
- **Admin-only accounts**: Administrator, the site's Master user, and any user holding System Manager or ESTAVO Master (Flexsource operators, 4.4; no estate role can grant these). On the public path:
  - password login, login by email link, password reset and API keys for them all get the **same answer as an unknown user** (the 1b guard, extended from Administrator and the Master to this set);
  - a Master signed link is refused like an invalid one, and impersonation is refused.
  - On the admin channel they work as specified in section 10, with 2FA for password logins.
  - Estate staff and residents are unaffected on both paths.
- **Sessions**: cookies are per host, so the admin hostnames hold their own cookies. On the server, each session records the channel it was made on. A session of an admin-only account is honoured only on the admin channel; replayed on a public host, it is ended and refused. So a public session never carries Master rights.
- **TLS**: an internal CA.
  - Its key stays on Gabriel's Mac, like the age key. billing-main generates the key and a CSR for `*.admin.flexsource.internal`, Gabriel signs it (397 days), and the admin machines trust the CA.
  - Not plain HTTP: the last hop from 10.100.56.1 to billing-main is unencrypted LAN even when the admin machine comes in over Tailscale, and admin cookies and Master links must not cross it in clear. Cookies on the admin channel are `Secure`.
- **Master links** (`ops/master.py open`) print the admin URL, `https://<tenant-id>.admin.flexsource.internal:8044/...`. Generated links that go to people (emails, WhatsApp) keep using the site's public `host_name`.
- **Checks**: `ops/check_stack.sh` checks both channels; `ops/check_admin_nginx.sh` checks the two nginx configurations in throwaway containers.
- **Switch (my choice)**: the channel rules are enforced only after `ops/stack.sh admin-enforce on`, which first checks that the admin frontend answers for every active tenant. Until then the sites behave exactly as before, so Master access never depends on a half-built channel. A missing secret file means there is no admin channel at all.
- **Password reset and the email login link** for an admin-only account on the public path are not wrapped: both already answer generically, and a login by link ends in the same refusal as a password login (every login passes the `on_login` guard).

### 4.4 Single sign-on for Flexsource operators (Gabriel, 19 Dec; design mine; built 20 Dec, guide in [`docs/single-sign-on.md`](single-sign-on.md))
It replaces per-site Master logins. Client users stay local to each site.
- **One central operator identity, on the console site** (4.2), admin channel only.
  - Operators are users of the console site with the role profile **"Flexsource Operations Master"**. The first member is `gabriel.adeyemo@flexsourceltd.com`; further operators are added to that profile centrally.
  - **2FA is mandatory** for that role (Frappe's role-level 2FA, by authenticator app).
- **The console site is the OIDC provider** (Frappe's own OAuth 2 / OpenID provider): one OAuth client per tenant site, with the redirect URI on that site's admin hostname. The client secret is kept in `secrets/`, never printed.
- **Each tenant site trusts it for operators only.**
  - Through its own small OIDC client: authorisation code flow with PKCE, `state` and `nonce`, and the ID token checked against the console's signing key. It is served only on the admin channel.
  - Frappe's social login is **not** switched on for tenant sites, because it would match any local user by email.
  - An operator who signs in gets a session as **the site's Master user** (the account provisioning creates). The operator's own identity (email and the token's `sub`) is kept in the session and written into every Master Action Log entry of that session.
  - The site accepts the login only if the token says the person holds "Flexsource Operations Master". Estate users can't sign in this way, and nothing about their local login changes.
- **At inception, `provision_tenant.sh` creates the site's Master account with no password** (as today) and registers the site's OAuth client. **SSO is the only way in.**
- **Removal is central.**
  - Taking someone out of the profile stops their next sign-in on every site, because the console won't issue the claim.
  - Operator sessions on tenant sites last at most 8 hours.
  - "Revoke" in the console also ends that operator's open sessions on every site at once, through each site's internal endpoint, with a signed request.
- **Signed one-time links stay, as break-glass only** (for when the console or SSO is down). Every use is logged as today and **alerted** at once (email to the platform alert address, and the platform digest).
- **Tests**:
  - an operator signs in to a site by SSO on the admin channel, gets the Master session, and their identity appears in the Master Action Log;
  - SSO on the public path is refused;
  - a token without the role, an expired token, a token for another site or a replayed one is refused;
  - an operator removed centrally can't sign in anywhere, and Revoke ends their sessions;
  - estate users' local logins are unchanged;
  - a break-glass link raises the alert.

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
- **Bank transfers: Pay with Transfer (PWT), on our own page** (Gabriel, 20 Dec; replaces the DVA plan, because permanent virtual accounts require BVN and we will not use them).
  - **How it works**: "Pay with transfer" asks estavo-hooks, which calls Paystack's Charge API with `bank_transfer` for that one payment (our reference, our prefix, the tenant's subaccount, `transaction_charge` and `bearer` as for checkout). Paystack answers with a **one-time account number, bank name, account name and an expiry**. The site shows them on its own page, with the exact amount and a countdown, and the payer pays from their banking app. The flow after that is the one Squad had: the `charge.success` webhook (routed by our prefix like a card payment), a verify when the payer taps "I've paid" or the page polls, a wrong amount held as a mismatch for the right transfer, expiry, and posting through the same payment entries. Checked in Paystack's test mode on 20 Dec: the call returns `pending_bank_transfer`, the account number, the bank and `account_expires_at`.
  - **Card stays on Paystack's hosted checkout**, with the channel list restricted to cards, so the two buttons do what they say.
  - **Permanent DVAs are not used.** The DVA code (assignment, `dva-sync`, the cut-off deactivation of decision 5) stays in the repository switched off (`HOOKS_DVA_ENABLED=0`) and is not to be enabled; removing it is left for Gabriel to decide.
  - Open with Paystack (Q8): that PWT accepts a subaccount, `transaction_charge` and `bearer` in the same call, and what happens on an under- or overpayment. Until the subaccount exists, staging tests PWT in the no-subaccount mode.
- **(superseded, kept for the record) Dedicated virtual accounts (DVA)**: one per paying customer, assigned with the tenant's subaccount (or a split code); applied only if Paystack confirmed BVN was not mandatory.
  - **Routing**: DVA payments carry Paystack's own reference, not our prefix. estavo-hooks therefore routes them by the DVA account number or customer code, from the map it keeps when it assigns them, and still checks the subaccount on the event.
  - **Licence cut-off** (decision 5, Gabriel 19 Dec): at the payment cut-off estavo-hooks **deactivates the tenant's DVAs** at Paystack; on renewal it **assigns them again** to the same customers and subaccount. If Paystack gives a new number, the old one is recorded as replaced and the site shows the customer's current account. Money that still reaches a deactivated account is routed and recorded (9.2). Checked hourly and by `cli dva-sync`; every change is kept in the ledger (`dva_states`).
- **Per-estate statement** of collections and fees (gross collected, Paystack fees, Flexsource fees, net to the estate) on each site, and the platform digest totals Flexsource's fees.
- **Dropped**: the "Due from Flexsource (clearing)" account, the payout command and the settlement-payout report.
- **Flexsource is the collector** (Gabriel, 18 Dec): every payment is taken on Flexsource's Paystack account. For a resident-paid tenant the split sends Flexsource's fee to Flexsource and the estate's share directly to the estate's subaccount, settled T+1. A company-paid tenant pays Flexsource through its term licence (typically 1 year) and its residents' payments go to its subaccount with a 0 split.
- **Keys**: phase 3 is built and tested on Paystack **test keys**; live keys are installed only after Flexsource's Paystack approval, and live payments stay off until then.
- **Open with Paystack**: how a refund on a split transaction is allocated between the main account and the subaccount (open decision 3).
- **Rent billing** (rental clients, and estates that manage rented units) is specified in [`docs/spec-rentals-module.md`](spec-rentals-module.md): one payee subaccount per building, the ESTAVO fee on rent with VAT in three modes, leases, rent schedules, rent reviews, quit notices, move-out and the exit certificate. Its section 16 is its decision log.

**Test and live, fully separated** (phase 3b, Gabriel 19 Dec):
- **Two keys, kept apart.** estavo-hooks holds the test key and the live key in separate files, `~/estavo-stack/secrets/hooks/paystack-test.env` and `paystack-live.env`. Each holds one line, `PAYSTACK_SECRET_KEY=<key>` (a bare key line is also accepted).
  - `ops/tenant.py paystack-key test|live` stores a key. It asks for it without echo, never prints it, and writes the file with mode 600.
  - **`sk_live_` is refused as a test key and `sk_test_` as a live key, everywhere**: when it is stored, when estavo-hooks loads it (a file holding the wrong kind counts as no key and is reported as a mismatch), and in every call.
  - The phase 3 file `paystack_secret_key` is moved to `paystack-test.env` once, by `ops/tenant.py paystack-key migrate`, which prints nothing of the key. It moves the file only if it holds a test key. Until then estavo-hooks reads the phase 3 file as the test key (never as the live key).
- **Each tenant has an environment**: `payments.environment: test | live` in its registry entry, **default test**.
  - Only ESTAVO Master switches it: `ops/tenant.py paystack-environment <tenant> live --confirm --requested-by "<name>"`. A staging tenant can never be live.
  - Every switch goes in the registry log (`payments.environment_log`, with who, when and who asked), in `~/estavo-stack/master-actions.jsonl`, and in the site's Master Action Log.
  - The site's gateway account environment (`sandbox` = test, `live` = live) must match it. estavo-hooks refuses a session or a self-test from a site whose account environment differs from the tenant's, and the site shows that mismatch in plain words. On the site, only ESTAVO Master can set a gateway account to `live`.
- **Per-environment Paystack objects.** Subaccount codes, customers and DVAs are separate objects in each Paystack mode, so the platform ledger stores each with its environment and reads only the tenant's current one. A test subaccount is never used on live, and the reverse.
- **Separate webhook paths**: `https://hooks.flexsourceltd.com/paystack/webhook/test` and `/paystack/webhook/live`. Each path verifies the signature with its own key only, and checks Paystack's `data.domain` against the path when it is present.
  - **The phase 3 path `/paystack/webhook` is retired** (404). No Paystack account has been pointed at it yet, and one path per mode leaves no doubt about which key judged an event.
  - An event is routed only to a tenant whose environment matches its path. Otherwise it is kept as unrouted ("environment mismatch") and never forwarded.
  - The forward to the site carries the environment inside the signed message. The site accepts an event only when that environment matches the issuing gateway account's environment. So a test event can never post on a live tenant, and the reverse, even if one check upstream failed.
- **Postings**: in test they use Mode of Payment "Paystack (Test)" and the "Paystack Clearing (Test)" account (as built in phase 3). The platform ledger marks the environment on every event, share, subaccount, DVA and refund. A test tenant shows the demo banner: the site's Demo payment mode needs a sandbox account, and Live mode is refused on a sandbox account or a test tenant.

**"Test Paystack" button** (phase 3b): on the site's gateway account, for **ESTAVO Master and System Manager only**. Every press, with its result, goes in the Master Action Log. It asks estavo-hooks to run these checks and shows each as pass or fail, in plain words:
1. **Key**: one harmless authenticated read (verifying a made-up reference, which Paystack answers "not found" when the key works). A refusal shows Paystack's own reason.
2. **Environment**: which environment the key belongs to (test or live, from its prefix). It is refused if that differs from the tenant's environment or from the gateway account's.
3. **Webhook URL**: the one to register in Paystack for that environment, e.g. `https://hooks.flexsourceltd.com/paystack/webhook/test`.
4. **"Send test webhook"**: estavo-hooks builds a fake `charge.success` with reference `SELFTEST-<nonce>` and `metadata.estavo_self_test = <nonce>`. It signs it with that environment's key and POSTs it to the public URL, through Cloudflare and NPM. The public listener then reports, per check:
   - **path**: the request arrived from NPM with `CF-Connecting-IP`;
   - **IP check**: the source it recovered. That source is billing-main's own address, not one of Paystack's, so the report says a real event from there would be refused. The self-test is let through only because it carries a valid one-time nonce;
   - **signature**: verified with the environment's key;
   - **environment**: the path's environment matches the tenant's;
   - **not posted**: the event was not routed or forwarded.

   The nonce is issued by estavo-hooks for this one press, expires after 2 minutes and works once. The body of a non-Paystack source is read only while a nonce is open; otherwise that source gets the 404 as before. The self-test cannot post: its reference matches no tenant prefix, the listener stops before routing, and the site also drops any `SELFTEST-` reference or self-test marker. The result is kept in the platform ledger (`self_tests`).

**While Paystack KYC is pending: test payments without a subaccount** (phase 3b): a tenant may take **test-mode** payments on the main account only (no split) when all of these hold:
- the registry entry has `payments.allow_no_subaccount: true`. It is off by default and set by ESTAVO Master. On 19 Dec it is set for demo-estate and rent-portal;
- the tenant is `staging: true`;
- the tenant's environment is test;
- the tenant has no subaccount yet.

Such a payment is initialised without `subaccount`, `transaction_charge` and `bearer`. The rest runs as normal: checkout, Paystack's test bank or card, the webhook through Cloudflare and NPM, verify, and posting. The platform ledger records the share as "split skipped (no subaccount, test)", and the site's Gateway Transaction notes it. estavo-hooks refuses it on live, on a non-staging tenant, or once a subaccount exists, whatever the flag says.

**Build order and the live rule** (Gabriel, 19 Dec): phase 3b is built in this order: (1) the "Test Paystack" button, (2) test payments without a subaccount, (3) test and live separated. **Every tenant stays on test until (3) is finished and tested**; no tenant is switched to live before then. Until (3), the button and the no-subaccount mode work on the test key only, the test webhook path `/paystack/webhook/test` is added beside the phase 3 path, and the phase 3 path is retired in (3).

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

- `tenant_type` = **estate** (units, occupants, access codes, gate, levies, move-in/out) or **rental** (rent billing: properties, tenancies, rent periods, deposits, service charge, renewals; specified in [`docs/spec-rentals-module.md`](spec-rentals-module.md)).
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

> **Current model (Gabriel, 21 Dec): the licence wallet, in [`spec-licence-wallet.md`](spec-licence-wallet.md)** (plan: [`plan-licence-wallet-3w.md`](plan-licence-wallet-3w.md)). It replaces 9.3 and 9.5 below; 9.1 (the signed licence) and 9.2 (grace and hold) stay, and the wallet drives them. 9.3 and 9.5 are kept for the record.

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
| E − 7 days | **Cut-off, notice stage only** (Gabriel, 26 Dec, replacing the payment cut-off of 18 Dec): the warnings begin. **Nothing closes for residents:** online payment stays open in the cut-off, in grace and on hold, and no DVA is deactivated. |
| E to E + G | Grace: warnings only; everything works |
| After E + G | **Hold**, until a new licence is issued |

- **Hold**:
  - **A hold pauses the estate's staff tools, and nothing a resident does** (Gabriel, 26 Dec; the same as an empty credit, 4.5). Residents, landlords and visitors to the pay pages are not affected: they sign in, see their bills, pay online and get receipts, and the resident pages stay available. The text below is shown to staff only.
  - **Desk users**, Estate Administrators included, see the fixed platform text "ESTAVO licence expired. Contact Flexsource for ESTAVO renewal."
  - **Creating a new access code** answers "New access codes are temporarily unavailable. Please contact your estate management." (Q62). "This service is temporarily unavailable…" is kept as a constant and no longer shown.
  - Both texts are platform-level: not settings, not translatable and not overridable by branding.
  - Staff whitelisted endpoints and the desk refuse; residents' endpoints answer.
  - **Invoices keep being raised and sent**, and every resident notice carries on (Gabriel, 26 Dec, replacing the 19 Dec rule that silenced them): invoices, reminders, receipts and check-in notices, by e-mail and WhatsApp as the estate has them set.
  - **Every scheduled job keeps running.** Nothing is muted: the e-mail queue, WhatsApp and the jobs behave as they do outside a pause. The only thing the pause stops is the estate's staff tools.
  - **New visitor codes can still be issued** (Gabriel, 26 Dec, replacing Q62's block on new codes): a lapsed licence and an empty credit are one pause.
  - ESTAVO Master is not held. It records cash and transfer payments during hold (section 10).
  - **Exceptions**:
    - payment webhooks are verified, recorded and posted at once, so no money goes unrecorded; only the receipt is sent;
    - **the gate keeps working** (Gabriel, 26 Dec, replacing the 18 Dec manual-verification mode): it keeps verifying the codes already issued and logging entries (`lookup`, `check_in`, `exit_check`, `record_departure` and the guard's own sign-in and end-of-shift answer on hold), because residents' security is not part of the pressure. **Creating new codes** (WhatsApp, the portal, the desk) and every staff tool stay blocked, and every notice stays stopped. The Manual Gate Entry record is kept for the entries already made; nothing writes new ones.
  - All data is kept. A new licence restores everything at once.
- **Renewal** is manual, by ESTAVO Master only.
- **Data export after expiry** is done by ESTAVO Master only, as a paid service. There is never self-service export.
- **Platform digest**: a daily job on the ops host reads every tenant's licence state. It sends Flexsource one line per tenant within 30 days of expiry, in cut-off, in grace or on hold, plus Flexsource's fees per estate (section 6).

### 9.3 Method 2: resident-paid (Technology Service Fee)

> **Superseded in part by 9.5 (Gabriel, 20 Dec).** Where this section differs from 9.5 (fee set per fee type, online-only fee line, no monthly statement of offline fees, no part-payments, the lockout in place of "unpaid fee", refunds as credit notes, fee-only payments), 9.5 wins.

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

### 9.5 Final licensing and revenue models (Gabriel, 20 Dec; supersedes all earlier notes)

> **SUPERSEDED on 21 Dec by [`spec-licence-wallet.md`](spec-licence-wallet.md)** (the client pays Flexsource from a prepaid wallet; residents never see an ESTAVO fee). Kept for the record only. Not built.
**Exactly one model per estate.** Flexsource is always in the collection path, and the per-payment split stays (Q37 = a): every online collection carries the estate's subaccount.

| Model | In the licence (9.1) | Who pays ESTAVO | Collections |
|---|---|---|---|
| **A. Annual licence (estate-paid)** | method company, mode term (N years) | the estate, outside ESTAVO | subaccount, `transaction_charge` = 0, `bearer` = subaccount: Flexsource never pays Paystack fees on estate money |
| **B. Resident-paid ("Technology Service Fee")** | method resident, no expiry | each resident, per payment | subaccount plus Flexsource's charge = the ESTAVO fee lines being paid; Paystack's fee shared in proportion between Flexsource and the estate |
| **C. Perpetual** | mode perpetual | outside ESTAVO | as A |

- **A**: the licence is paid outside ESTAVO. The Master activates it for N years, **referencing the payment**, and every activation is audit-logged (`ops/license.py` records the reference with who asked). On expiry, services go on hold per 9.2.
- **C**: ESTAVO treats it as never expiring. Maintenance and feature agreements are handled outside ESTAVO. New features still ship **disabled**; the Master enables them per estate (8.3).
- **B, the fee**:
  - It is configured **per fee type**, not globally: mode **percent | fixed**, a value, an optional minimum and maximum. For example, the monthly contribution carries +₦300; waste, levies and access codes carry no ESTAVO fee.
  - It is shown as **its own line on the invoice**. VAT on the ESTAVO fee is **configurable** and applies (confirmed).
  - **Billable unit: residents.** A live-in landlord counts as a resident.
  - **Arrears**: each month's ESTAVO fee is owed separately, and access returns once all are settled.
  - **Online amounts are predetermined, so there are no online part-payments.**
  - **Governance**: the estate's approval of the ESTAVO fee line (approver, date, document) is stored on the estate record. **Model B cannot be activated without it.**
- **B, the mechanism for proportional bearing (tested in Paystack's test mode on 20 Dec, Q38)**: use a **split group** (`split_code`) with `bearer_type: all-proportional`, not `subaccount` plus `transaction_charge`.
  - A split group with flat shares for the payment (the estate's amount to its subaccount; Flexsource keeps the remainder) shares Paystack's fee in proportion to each party's share. It is created per payment by `POST /split` and attached by `split_code`. The shape of a paid transaction is `data.split.shares` (what each party nets, with the fee each bore).
  - The `split_code` is accepted by `/transaction/initialize` and by `/charge`, for a card and for `bank_transfer`.
  - A `split` **object** (dynamic split) is accepted by initialize but **ignored by `/charge`**, so it is not used. A `bearer` value on `/charge` made no difference in the test.
  - Models A and C keep `subaccount` + `transaction_charge: 0` + `bearer: subaccount`: the estate bears all of Paystack's fee, Flexsource none.
  - Not proved in test mode: a completed transfer (Paystack's test mode cannot complete one, so the proportional fee on a transfer is checked only once, in live mode) and a completed hosted-checkout payment with a split group (a card charge through `/charge` stood in for it).
- **B, the fee line is online-only.**
  - A tenant admin cannot mark it paid, waive it or record it offline. Only a **successful Paystack payment** or **ESTAVO Master** (audited, with a reason) can clear it.
  - Offline payments, in full or in part, apply **only to the estate's lines**; the ESTAVO fee line stays open.
  - A resident can pay open ESTAVO fee lines on their own online: the **full amount goes to Flexsource, no estate share**.
  - There is **no** estate-share netting, recovery ledger, monthly statement of offline fees or estate invoicing for offline payments.
- **B, lockout.** While any ESTAVO fee line (or other outstanding bill, per the estate's rules) is open, the resident can sign in **only to view and pay outstanding bills**; everything else is locked until settled. **"Features kept during lockout"** is a per-estate, **Master-only** setting; the default is the pay page only.
- **Refunds.** The ESTAVO fee on a refunded payment is returned by Flexsource as a **credit note** (or a process outside ESTAVO). It is **not** netted against later online payments. ESTAVO records the credit note against the resident and the original payment.
- **Safeguards (from Q37)**:
  - the estate's bank account is checked with Paystack's `/bank/resolve` before a subaccount is created;
  - a `split_status` (not configured, active, disabled) that only the Master edits;
  - a **logged history of every payment-configuration change** (who, when, old and new values);
  - an alert to the Master when a payment's split does not match the tenant's;
  - a README section on per-estate payment set-up;
  - **the no-split exception fails closed**: a charge without a subaccount is allowed only if the tenant is a staging tenant **and** the key is a test key (and the flag of 3b is set). A test covers each way of failing it.

### 9.4 Tests

- **Licence:**
  - demo expiry;
  - term expiry: cut-off at E − 7, grace, then hold, with each grace length from 1 to 4 weeks;
  - perpetual never expires;
  - a forged, edited, missing or copied licence alerts Flexsource and starts grace;
  - an Estate Administrator cannot change the licence through desk, the REST API or a database edit;
  - an Estate Administrator is locked out during hold, while residents, landlords and the pay pages are not;
  - a payment recorded by the Master during hold is posted;
  - renewal restores service;
  - a webhook for a session started before the cut-off is recorded and posted during grace and hold; the only notice sent is the payment receipt;
  - a new payment session is never refused by the licence, in the cut-off, grace or hold, at the site and at estavo-hooks; no DVA is deactivated;
  - the gate keeps verifying issued codes and logging entries on hold, while issuing codes and staff tools stay refused;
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
  - **Never through a tenant's login page.** From phase SSO on (4.4), operators sign in by SSO on the admin channel. The signed link below then stays as **break-glass only**, logged and alerted. It opens a tenant, or a specific user, with a **one-time, short-lived signed link**:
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
    - **no approval** for assigning units to existing charges (adding or removing a unit's charge, who pays it, on or off), initial set-up at onboarding (the estate's first charge schedule, a new unit's first charge rows), or routine occupant changes;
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
- **estavo-master**: ~~no published port, on its own `estavo_master` network, and Gabriel connects the Twingate connector~~ replaced on 19 Dec: served only on the admin channel (4.3).
- **Unit suspension** is a status, and each enabled service decides what it withdraws (8.1).
- **Repository**: no `upstream` remote and no sync (Gabriel updated `CLAUDE.md`).
- **Rental go-live**: rental defaults (5r) first; email-only at launch.
- **WhatsApp (section 5)**: one number per estate, routed by phone_number_id; Flexsource's or the estate's own WABA per tenant; no number = email-only with no fallback; staging on Meta's test number, except +234 707 000 0939 on demo-estate as a recorded temporary exception until the first customer tenant's onboarding.
- **No customer-specific code** (8.3): a customer's request becomes a generic, Master-enabled feature for every tenant.
- **Working mode**: phases are built in order without pausing; implementation decisions within the spec are made by Claude and logged below with a reason.

Decision log (implementation choices within the spec, one line each):
- *30 Dec, R5b/R5c move-out, settlement and the Certificate of Exit (mine)*: `Lease Move Out` (date, condition, keys; recording ends the lease through the normal status rules, completes a running quit notice, and `schedule.rebuild` stops periods that begin after the move-out date; the unit's Vacant status is derived from the lease records, so it follows) with a statement computed from the books and never written back to them: unpaid rent, late fees (invoices flagged `rent_late_fee`) and other charges of the unit's renters, plus the agreed deductions, less the lease's recorded deposit; settled offline and recorded, then frozen. `Exit Certificate` (EXC-year-number, PDF with a QR, e-mailed, kept as a Lease Document): issued at settlement when the net is zero or less or the renter has paid it; otherwise BLOCKED (the default, settlement still recorded) until staff record the payment, or issued marked `Issued with a balance` with a reason. The public page `/exit-check/<code>` uses a random code (the number alone is sequential and guessable), shows number, name, unit and dates only, never amounts or whether a balance was owed, and says a withdrawn certificate can no longer be confirmed. WhatsApp delivery of the certificate waits for the Q12 templates.
- *30 Dec, R5a quit notices (Gabriel's defaults; renewal offers approved including no acceptance by silence)*: a `Quit Notice` record (Draft, Served, Acknowledged, Withdrawn, Completed at move-out (R5b), Holding over). Period: the lease's own `quit_notice_months` (from its agreement) wins, else the estate setting per frequency (monthly 1, quarterly 3, half-yearly 3, yearly 6 months: Lagos Tenancy Law 2011 s.13(1), with the settings text that it does not apply in Apapa, Ikeja GRA, Ikoyi, Victoria Island or outside Lagos; the lawyer confirms); the suggested quit date is served-on plus the period; an earlier date warns and marks the notice short, never blocks. A landlord's notice uses the confirmed-opening gate (`notice_gate`), hand or post service needs a scan, and the renter's "I have received this notice" is an acknowledgement, not agreement. A renter's own notice is recorded by staff and acknowledged to them by PDF. Mine: the lease goes to Notice served and `schedule.rebuild` makes no period after the quit date (the period it falls in is kept, billed rows never change; withdrawing restores them); Notice served can return to Active or Expiring on withdrawal; reminders fire once at the nearest of 30, 7 and 1 days, never daily; past the quit date the notice becomes Holding over and the unit shows Holding over (`occupancy`), with one alert to the office and the owner. Arrears alert: unpaid balance of rent invoices already due over the monthly equivalent of the rent in force; 6 months for monthly and 12 for quarterly and half-yearly leases (yearly: none); once per lease (`arrears_alert_on`); ESTAVO changes nothing on the lease. Left for R5b/R5c: move-out, the settlement statement and the exit certificate.
- *30 Dec, R4d renewal offers (mine; Gabriel's decisions on /n/ and the check retries)*: a `Renewal Offer` record (Draft, Offered, Accepted, Declined, Lapsed, Withdrawn) on the same personal-link gate as rent reviews (`notice_gate`: a bare GET records nothing). Accept makes the renewal lease as a Draft through `leases.make_renewal` (staff activate it; the old lease becomes Renewed then); Decline alerts the office. Mine: **no acceptance by silence** (a renewal is a new agreement), so an offer nobody answers lapses on its date and the office is told once; the terms must be a whole number of rent periods; the rent defaults to the rent in force on the new start date; the offer is open 14 days, never past the day before the new term starts; the unopened alert, fresh link, hand/post service with a scan and staff-recorded written acceptance work as for rent reviews. The estate announcement links (`/n/`) stay ungated (Gabriel): the Announcement Reach report labels its opened column "may include automatic e-mail scanners" and acknowledged "the reliable figure". `check_stack` writes every no-answer retry, with its time and the last log lines of the admin frontend and consoles, to `~/estavo-stack/check-stack-retries.log`.
- *30 Dec, R4c: an opening counts only after the renter confirms who they are (Gabriel's decision; spec 17.6; supersedes the R4b opening rule)*: a plain GET of a personal notice link records nothing, so a mail filter or link scanner never counts as delivery. The page shows "View my notice"; the opening is recorded when the renter then signs in to the portal as one of the lease's renters, or confirms a 6-digit code (10 minutes, 5 tries, single use, 5 codes an hour) sent to the e-mail on record (the phone channel joins at the same seam when the Q12 templates are approved). Only then does that browser (a signed cookie) see the notice and its Accept and Object buttons, and an answer without the confirmation is refused. The gate is a shared module (`rentals/notice_gate.py`) that any notice with a personal link will use (quit notices and renewal offers next). Mine: the estate's announcement links (`/n/`) are not legal notices and keep their plain first-opened tracking; the unopened alert and fresh link are unchanged (a bare visit does not stop them).
- *30 Dec, rent review: silence needs evidence of delivery (Gabriel's decision; supersedes choice 1 of R4a; built with R4b)*: an unanswered notice becomes binding the day before the first affected rent is invoiced ONLY if delivery is evidenced (the renter opened the personal link, or staff recorded service by hand or post with a scan); with no evidence that rent goes out at the old figure, staff and the owner are alerted once to serve by hand, and once delivery is later shown the new rent starts at the first period after the evidence and at least the notice period away (the review's date moves, with a note); the client setting `rent_review_silence_accepts` (default on) switches silence off, then an explicit Accept or staff-recorded written acceptance is needed. Mine: an evidence date no later than the day the rent is due to be invoiced leaves the date alone (the notice period counts from service); the unopened alert (setting `notice_unopened_alert_days`, default 3) e-mails staff and the owner once and sends a fresh link, which stops the old one working (only a hash is kept); a rent review's alerts are plain e-mails from the daily rent job, which the message dry run already covers.
- *30 Dec, R4a rent reviews (mine)*: a `Rent Review` doctype on the lease; the lease's own `rent_amount` stays the rent it began with and `reviews.rent_for(lease, period_start)` (binding reviews: Accepted or Effective) decides each period, called from `schedule.rebuild`, so invoiced rows never change and unbilled ones follow. Choices the spec left open: (1) **an unanswered notice becomes binding the day before its first affected rent is invoiced** (effective date minus the lease's invoice lead days minus 1), because a review that only became binding on its own date would let the first rent go out at the old figure; (2) an objection blocks it until staff **confirm** (with a note) or **withdraw**; a revised proposal is a new review; (3) one open review per lease; (4) the notice period is two settings (1 month for monthly rent, 3 months for the other frequencies) and the notice words are a client-editable setting, defaults to be lawyer-reviewed (spec 13 open item stays); (5) the renter answers on a personal page `/rent-review/<token>` (the same pattern as the registration link; the demo estate has a check link and the clickthrough opens it); WhatsApp ACCEPT/OBJECT wait for Q12 templates; (6) a renewal continues at the rent in force unless a rent is given. Board generalisation for notices and the owner copy are still to do (R4b).
- *30 Dec, rent held for owners (Q66 accepted; mine)*: offline rent (a Payment Entry by any mode but Paystack against a rent invoice) is held for the owners until the Finance Office pays it over. The report splits each payment by the owners' shares on the payment date (the shares were for statements, but holding a figure per owner needs the split; no money moves by it). A **Rent Handover** record (Finance Office; never edited or deleted; refuses more than is held) posts Dr Rent Payable to Owners / Cr the cash or bank account of the mode; a mistake is a negative reversal record linked to the original, once. Rental licences already refuse unset rent fee terms for a client (`require_priced`: `rent_fee_percent` and `rent_fee_minimum_per_unit` must both be given).
- *21 Dec, billing redesign: the licence wallet (Gabriel's decision)*: [`spec-licence-wallet.md`](spec-licence-wallet.md) replaces spec 9.5 (models A/B/C) and phase 3a's resident-paid fee. The client owes Flexsource, from a prepaid wallet debited on the 1st; a capped sweep from each online payment refills it; an empty wallet leads to grace and hold, never to a lockout of residents. Phase 3a is superseded by **3w** (plan in [`plan-licence-wallet-3w.md`](plan-licence-wallet-3w.md)). My choices in the plan: the wallet lives in estavo-hooks' ledger (one source of truth, the site reads it); 3w is split into 3w-1 and 3w-2 (WhatsApp metering) because the status log it meters is in phase 2; the monthly jobs run in hooks' own scheduler; the site reports unit counts and a peak per month (`Unit Count Month`).
- *20 Dec, SSO as built (S; mine)*: tested end to end on the real stack (the console site, two tenants, a real 2FA login). Choices the build forced:
  - **revoke goes through bench, not an endpoint**: `ops/console.py revoke` runs `estate_ops.sso.revoke_operator` on each tenant site through the backend container, so there is no network endpoint that can end sessions (spec 4.4 said "a signed request to an internal endpoint");
  - **the ID token's issuer is the internal address the tenant called** (Frappe sets `iss` to the request's own URL), not the public console URL; the signature already ties the token to the console;
  - **the console is exempt from licensing** (`estavo_console`): it is the platform's own site, never in grace or on hold;
  - **the authenticator is marked set up when `operator-2fa` hands over the URI**, because Frappe otherwise e-mails a QR code on first login and the console has no outgoing mail; Frappe keeps that flag under its own `__2fa` parent;
  - **the admin frontend passes `Host` with its port** (`$http_host`), or every absolute URL Frappe builds loses `:8044`;
  - **warnings are written**: `frappe.logger` drops everything below ERROR, so a helper sets INFO (this also fixes phase A's forged-header warning);
  - an operator's Master session and a signed-link session both end after 8 hours;
  - the Master Action Log gains an `operator` field.
- *20 Dec, licensing and revenue, final (Gabriel; details mine)* **(SUPERSEDED 21 Dec by the licence wallet, the entry above)**: models A, B and C and the rules of section 9.5; the per-payment split is kept (Q37 = a). My choices:
  - A, B and C map onto the existing licence fields (method and mode), so `ops/license.py` and the signed licence need no new model, only the fee schedule, the payment reference and the approval record;
  - section 9.3 stays for history with a pointer to 9.5, and the "monthly statement", "unpaid fee after N days" and "refunds reverse both legs" rules in it are dropped;
  - the safeguards of Q37 become their own small phase (3e), before 3a.
- *20 Dec, bank transfer = PWT on our page (Gabriel; design mine)*: permanent virtual accounts need BVN, so they are not used; "Pay with transfer" uses Paystack's one-time Charge-API account shown on the site's own page, as Squad's flow did (section 6). My choices:
  - estavo-hooks gets one new internal call, `/v1/transfer`, beside `/v1/initialize`, and the site's existing Squad-era fields on Gateway Transaction (account number, name, bank, expiry) and mismatch handling are reused;
  - the card button gets a channel list of cards only;
  - the DVA code stays, switched off, until Gabriel says to remove it.
- *19 Dec, SSO for operators (Gabriel; design mine)*: one central operator identity on the console site, with mandatory 2FA and the role profile "Flexsource Operations Master" (4.4). My choices:
  - the console site is the OIDC provider (Frappe's OAuth provider);
  - each tenant site has **its own OIDC client endpoint**, admin channel only, rather than Frappe's social login, which would match any local user by email;
  - an operator signs in as **the site's one Master user**, with their own identity carried in the session and in every Master Action Log entry, rather than one user per operator on every site. So removal is one central change, with nothing to sync to the sites;
  - operator sessions last at most 8 hours, and the console's Revoke ends open sessions everywhere;
  - signed links stay as break-glass, alerted on every use.
- *19 Dec, the console as the control plane (Gabriel; design mine)*: brought forward, ahead of rentals (4.2). My choices:
  - a Frappe site on the same bench running the same app (`console` module on by site config), not a separate service: it gets Frappe's OAuth provider, 2FA, desk and permissions for free;
  - **no keys and no Docker socket in the console**: actions go through a host-side ops runner with an allow-list of named actions on a Unix socket, which runs the existing `ops/` commands, and health comes from a host-written file;
  - v1 is read-only plus Open, v2 adds the actions.
- *19 Dec, admin channel (Gabriel; design mine)*: Master and Flexsource administration only on a private admin channel, `10.100.56.12:8044`, never via NPM/Cloudflare or Twingate (4.3; it replaces the Twingate design of 4.2). My choices:
  - **port 8044**, free on billing-main and next to 8042/8043;
  - **one wildcard dnsmasq line** (or generated hosts entries) for `<tenant-id>.admin.flexsource.internal`, set up by Gabriel; billing-main's dnsmasq is never touched;
  - **a shared secret header** set by the admin frontend and cleared by the public one, checked by Frappe in constant time, as the trust signal;
  - **admin-only accounts**: Administrator, the Master user, and anyone holding System Manager or ESTAVO Master;
  - **sessions bound to the channel** they were made on;
  - **TLS from an internal CA**, its key on Gabriel's Mac, not plain HTTP;
  - the 1b login guard is extended rather than replaced.
- *19 Dec, phase 3b (Gabriel; details mine)*: test and live fully separated, the "Test Paystack" button, and test payments without a subaccount while Paystack KYC is pending (section 6). My choices:
  - the phase 3 webhook path `/paystack/webhook` is **retired**, not kept as an alias: nothing points at it yet, and one path per mode leaves no doubt about which key judged an event;
  - the tenant's environment lives in the registry (`payments.environment`), because estavo-hooks routes by it; the site's gateway account environment must match it;
  - the key check is an authenticated verify of a made-up reference (answered "not found" when the key works), not `/balance`, which shows money and may be refused while KYC is pending;
  - the self-test passes the IP check only with a one-time nonce, valid for 2 minutes, issued for that press; non-Paystack sources are read only while a nonce is open;
  - "no subaccount" mode is a per-tenant flag, off by default and set by ESTAVO Master, and it also needs a staging tenant on test;
  - (step 3) estavo-hooks keeps one Paystack client per environment, each given only its own key; every call picks the client by the tenant's environment, so a test tenant's call can never carry the live key. A key file holding the other environment's kind is reported as a mismatch and the call answers 503;
  - (step 3) the ledger's existing rows (events, shares, subaccounts, DVAs, refunds) are marked `test` by the column's default: every one was made with the test key;
  - (step 3) the forward to a site is signed over `timestamp.environment.body`, and the environment also travels in `X-Estavo-Environment`; the site picks only gateway accounts of that environment, also for a reference it does not know;
  - (step 3) the site must send its gateway account's environment with every new session (`account_environment`); a session without it is refused, so an old site cannot open a session unchecked;
  - (step 3) the registry accepts `payments.environment: live` only with an `environment_log` entry ending in live with who asked, which only `ops/tenant.py paystack-environment` writes; it refuses live on a staging tenant and together with `allow_no_subaccount`. The command also needs the live key installed. It writes the registry entry, `master-actions.jsonl` and the site's Master Action Log;
  - (step 3) only ESTAVO Master (or Administrator, which works only from bench) can create a gateway account on live or switch one to live.
- *19 Dec, decision 4 (Gabriel; corrected the same day)*: `hooks.flexsourceltd.com` stays **proxied (orange cloud)**, on the same model as Kingsbay. The webcontrol VPS firewall already admits only Cloudflare's IP ranges to NPM, so estavo-hooks trusts `CF-Connecting-IP` on any request whose peer is NPM; the signature check stays. Dropped from the first version: the `X-Real-IP` Cloudflare-range check in estavo-hooks, NPM Advanced config, `http_top.conf`, the NPM access list and the Cloudflare skip rule (Bot Fight Mode is off on the Free plan). Cloudflare's ranges live in `ops/cloudflare_ranges.txt` as the reference for that firewall: **recheck the VPS firewall's Cloudflare ranges yearly** with `ops/cloudflare_ranges.py check`, and on any Cloudflare notice.
- *19 Dec, decision 4a (Gabriel; corrected the same day)*: NPM (public 46.62.238.49, off the LAN) reaches 10.100.56.12 over Tailscale (WireGuard) through the subnet router 10.100.56.1, which routes without SNAT. A tagged request through Cloudflare and NPM on 19 Dec arrived at estavo-hooks from **100.67.133.46**, NPM's own Tailscale address, as on Kingsbay's docker-server. So `ESTAVO_NPM_ADDRESS=100.67.133.46` (set 19 Dec). Option C (router rules) is not needed. **No `DOCKER-USER` rule on billing-main** (Gabriel, 19 Dec): the 10.100.56.0/24 subnet sits behind the gateway firewall at 10.100.56.1, which admits only what Gabriel allows, so the host-level rule drafted for 8042–8043 is not applied. Fallback if the path changes: Tailscale on billing-main. Outbound from billing-main and from inside estavo-hooks (19 Dec): api.paystack.co, graph.facebook.com, `*.r2.cloudflarestorage.com` and www.cloudflare.com all resolve and accept 443. Only DNS to 1.1.1.1 is blocked, and it is only a fallback resolver.
- *19 Dec, decision 6 (Gabriel)*: hold stays as 9.2: invoices are raised silently, payments are posted at once (webhooks, the Master's entries and the payment jobs), and the unit-suspension jobs pause. **Exception: the payment receipt to the resident is sent during hold**; every other notice stays blocked. Built as a scope around the receipt only (`enforce.receipt_on_hold`): inside it the notice guards let the receipt through and its email is sent at once, unmuted, since the email queue's flush job stays muted on hold. Tests (1a follow-up): a payment during hold posts exactly once, its receipt is sent, the invoice raised during hold sends nothing, every other notice is still suppressed, and a renewal restores the paused jobs with no manual step.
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
- *19 Dec, 3 (Gabriel, decision 5)*: DVAs are deactivated at the licence payment cut-off and reactivated on renewal. Paystack's docs could not be read from the server (HTTP 403), so re-assignment is written to accept a different number (old recorded as replaced, the site reads the current one) and is to be confirmed against Paystack's test mode when DVAs are switched on; DVAs stay off until the BVN question is answered.
- *18 Dec, 3*: each site gets its own estavo-hooks credential (`ops/tenant.py hooks-credential`); calls and forwarded events are signed HMAC-SHA256 over timestamp and body, refused outside 5 minutes. A site never holds a Paystack key, so a compromised site cannot move money for another estate.
- *18 Dec, 3*: the estavo-hooks ledger is SQLite on its own volume, append-only by triggers: one writer, small volume, nothing to run beside it; it can move to MariaDB later without changing the API.
- *18 Dec, 3*: estavo-hooks reads the licence copies in `~/estavo-stack/licences/<tenant>/` (newest valid) to refuse new payment sessions after the cut-off, so it needs no call into the site.
- *18 Dec, 3*: the Gateway Transaction field `squad_transaction_ref` keeps its name (relabelled "Paystack reference") to avoid a column rename in reports and data.
- *18 Dec, 3*: the Squad-only patches, adapter and pool are deleted, not migrated: ESTAVO serves new estates only.
- *18 Dec, 3*: estavo-hooks runs as two services from the same image: `hooks` (internal API, no published port) and `hooks-public` (only POST to the Paystack webhook paths, `/paystack/webhook/test` and `/live` since 3b), published on port 8043 (free on billing-main); `ESTAVO_NPM_ADDRESS` names the proxy whose forwarded client IP is trusted.
- *18 Dec, 3*: the reference prefix is the tenant's company abbreviation; once a tenant has taken a payment its prefix is locked (`ops/tenant.py lock-prefixes`).
- *18 Dec, 4*: one module (`estate_ops/branding.py`) answers who the estate is, read from the site's Estate Settings and its own URL on every call; nothing else in the code names an estate. Branding fields added to Estate Settings: display name, portal title, sign-in text, logo, favicon, page description, email sender name and footer, office email, the WhatsApp number shown.
- *18 Dec, 4*: WhatsApp templates are renamed `estavo_*` with neutral wording ("Estate notice:", "your estate account") and the footer "Powered by ESTAVO", because templates on Flexsource's WABA are shared by every estate; button links carry a `{PORTAL}` placeholder filled from the site's URL at submission. The estate-name parameter and per-estate mappings stay in phase 2.
- *18 Dec, 4*: free-text messages keep exactly the template wording (the existing tests require it); subjects and the owner-confirmation prompt use the estate's name.
- *18 Dec, 4*: the platform's service users move to `@estavo.example` (payment.gateway, whatsapp.service, resident.link), the same on every site; a patch renames them on sites provisioned earlier, so owner/modified-by history follows.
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
- *19 Dec, 6 (Gabriel)*: backups switch from per-tenant symmetric keys to age public-key encryption to one Flexsource recipient; the private key never comes to the server, so a compromised host cannot read past backups. The restore test therefore runs with the decryption off-server (`--decrypted -`); the server alone checks SHA-256 and the age header. Per-tenant R2 prefixes stay. age comes from Ubuntu's package (on billing-main unpacked into `~/estavo-stack/tools/age` without root until it is installed system-wide). Older `*.tar.enc` backups stay readable with their old keys until those are retired.
- *18 Dec, 1b*: the old roles are retired by a patch (`retire_old_roles`): their users and every stored link to them (role tables in settings, reports, workspaces) move to the new names, their permission rows and the staff roles' stray hash-named rows go, then the fixture is the whole permission set. Needed on any site built from the forked code; a new estate has nothing to retire.
- *18 Dec, 1b*: from the role table, staff are appointed only by the Estate Administrator and above (and only below the actor's level): an Estate Office cannot appoint a Security Gate. The Estate Administrator writes Estate Settings (it switches granted services; charge changes still go to the President), and the Estate Office writes and creates Units.
- *18 Dec, 1b*: the Master user holds every estate role except Auditor, since an Auditor account holds no other role and expires.
- *19 Dec, 1b*: the Estate Office writes and creates Units, while Blocks and Buildings (the estate's layout) stay the Estate Administrator's; the Administrator records refunds (full operations; the refund itself still needs the President's approval); the Former Residents report is for the President, Administrator, Office and Auditor.
- *19 Dec, 1b*: "Auditor" is now also the name of ERPNext's built-in role, whose standard rows grant email and share on some doctypes. The auditor set-up overrides them on every such doctype, so the estate Auditor keeps read, print, export and report only. Approval Request and Master Action Log are system-written (read-only for everyone); System Manager reads the Master Action Log.
- *19 Dec, 1b (Gabriel, confirmed)*: approval is not on every change to a unit's charge settings: only a unit's charge waived or set below the schedule (a waiver, above the threshold) or raised above it (a charge change) waits; a new unit's first charge rows are onboarding set-up and do not wait. Also no approval (Gabriel, 19 Dec, explicit): assigning or moving a unit between existing charge schedules (its unit type or building changes, its charge rows do not) and occupant changes (move-in, move-out, household and staff joining or leaving); the gate reads only a unit's charge rows. Tests cover each case: assigning, switching, re-billing and removing a unit's charge; a new unit's set-up; a move between schedules and buildings; move-in, household, staff and move-out; and a levy, a schedule change, a waiver above the threshold and a raise above the schedule still waiting.
- *19 Dec, 1b*: two deliveries of one payment at once can deadlock in MariaDB (seen on GitHub's runners, never on the stack): the losing delivery's processing is rolled back and run again, up to three times, and then finds the session resolved. The stored event is committed before processing, so nothing received is lost. CI's site is set up like the stack's test site (emails muted, wkhtmltopdf, an empty front-end asset map).
- *19 Dec, 1b*: a changed app JSON record must carry a newer `modified` (Frappe skips it otherwise and the site keeps the old one, as 1b's report roles and workspaces did); CI checks it (`tools/check_json_stamps.py`). (Fixtures are imported with force on every migrate, so the check skips them.)
- *19 Dec, 1b*: this Frappe refuses a User on the reserved `.invalid` domain outside tests, so the Master user is `master@estavo.example` and placeholder resident logins default to `@residents.example`; both are placeholder domains the email filter never mails, and `@residents.invalid` is still recognised. Found when migrate reached the after-migrate hooks for the first time on the test site (earlier migrates had stopped at the role-profile lock, unseen because the test runner discarded migrate's output; it now stops on a failed migrate).
- *24 Dec, 3w-1 (7b; Gabriel's VAT answer)*: statements and invoices (licence wallet spec 7). **Flexsource is VAT-registered; VAT is a set of platform settings, not code**: `vat_registered` (true), `prices_include_vat` (false: prices are quoted before VAT), `vat_rate` (7.5) and `flexsource_tax_id`. They are dated, append-only rows in estavo-hooks (who, when, why and from which day are the audit trail), changed with `platform-setting` today and from the Master console's operator role in console v2 (the console needs its own authenticated path to hooks first). A change applies from the 1st of next month at the earliest, never to a month begun and never to an issued invoice (each keeps its regime, rate and tax number); the tax number, which is only printed, applies from the day set. Before pricing: before VAT (default): each charge is debited with a `vat` entry beside it (the credit pays price + VAT), what the client must prepay, keep and be asked to top up is grossed up the same way, and the document is a "Tax Invoice" with net, VAT, gross and the tax number; VAT-inclusive: VAT is extracted from the price; not registered: no VAT line anywhere, "Invoice", nothing payable. **A Tax Invoice is never issued without a tax number**: the month is held (the later months wait, to keep the numbering in order), an `invoice_held` alert is raised once, and the job issues it on its next run once the number is set. The licence's own `vat_percent` term is no longer used for invoices. One statement per client, environment and closed month, issued by estavo-hooks after the 1st's 00:30 debits from a snapshot never edited; invoice numbers `FLX-<year>-<serial>`, one sequence per year across all clients, allocated inside hooks' ledger transaction. The platform's own books for a month (credit received as a liability, income recognised, VAT payable) come from the issued statements (`platform-ledger <period>`). Staff get the PDFs by e-mail from billing@ once a month and can download them on `/subscription-credit`. For a rental client the fee percent of rent is not grossed up and the per-unit minimum stays with R3.- *24 Dec, 3w-1 (8)*: **Annual renewal and Own maintenance invoices** are issued by hooks (`renewals.py`) when the date falls due: Annual 30 days (`renewal_invoice_days`) before the term ends, for a whole new term at annual_price x term_months / 12 less the prepay discount; Own 30 days before `maintenance_paid_until`, for a year of `annual_maintenance`. They are paid outside the credit by bank transfer, take VAT from the platform settings, share the FLX-<year> numbering with the monthly invoices, are held with an alert while a Tax Invoice has no tax number, and are e-mailed once to the Finance Office and President and listed on /subscription-credit. The Master records the transfer with `ops/tenant.py invoice-paid <number> --reference R` and renews the licence as before (no automatic renewal). **Top-up receipts** (Q50): "Receipt for licence credit" per top-up payment, `RCT-<year>-<serial>`, not a tax invoice; sweeps are itemised with a monthly total on the statement, with no receipts of their own. Job entries are now stamped with the job's own clock, which makes a catch-up run and the tests exact. **A full simulated quarter** (`TestASimulatedQuarter`: onboarding, subscriptions with VAT, a true-up, a top-up with its receipt, sweeps, statements and Tax Invoices through the real jobs on a test clock) checks that each statement reconciles, each month opens where the last closed, and the invoices, receipts and platform books agree with the ledger. It runs on a throwaway ledger rather than on demo-estate's, because the ledger is append-only and a simulated month would stay in its history for good.
- *24 Dec, after 3w-1 (invoice payment and reminders; Gabriel's request)*: an Annual renewal or Own maintenance invoice can be **paid on Paystack** (card or bank transfer, hosted page) from the e-mail's link and `/subscription-credit`: the payment goes to Flexsource's main account with **no subaccount and no split** (reference `<PREFIX>-INVPAY-...`, test and live apart as in 3b, a wrong amount is an alert and settles nothing; Paystack's fee is Flexsource's, the client pays the invoice's total). The webhook (or the payer's return) **marks the invoice paid, issues a receipt** (`RCT-...`, "Receipt for invoice payment", e-mailed like the others) **and queues the licence's renewal**; `invoice-paid` still records a bank transfer and does the same. **The renewal is signed only by `ops/license.py renew-paid`** (the one place that opens the signing key; hooks never holds it): Annual gets a new term from the day the paid term begins (a licence cannot start in the future, so a payment made early waits for that day), Own gets `maintenance_paid_until` moved to the end of the paid year at once. It only touches a tenant with `licence_auto_renew: true` in its registry file (a deliberate per-client switch); any other paid tenant is reported for renewal by hand. It has to be run on a schedule: Gabriel approves the cron. **Reminders**: for an unpaid invoice hooks records the stage reached once (14 days, 7 days, the day the term ends, then "grace started"; a late look sends only the stage it has reached) and the site e-mails each from billing@ to the Finance Office and President with a desk notice; a paid invoice is never chased.
- *24 Dec, console landing (Gabriel's request)*: the console site never ran the setup wizard (tenant sites do: `ops/provision/setup_tenant.py` runs it and aborts if it did not complete), so an operator landed on `/desk/setup-wizard` and was refused. The console does no accounting, so it needs no Company or chart of accounts: `sso.finish_console_setup` marks the apps' setup complete (and sets Nigeria, Africa/Lagos, NGN) instead of running the wizard, which would only add dead accounting data. It is part of `setup_console` (so `ops/console.py create` does it) and of the console's `after_migrate`, so a rebuilt or migrated console never lands there again. The operator role's home page is `/console`: a page for the operator role only that lists the tenants (from the OAuth clients the console already holds) with an Open link that starts the ordinary sign-in on the admin channel. It reads no tenant data and widens no permission. Console v1 replaces it with the full read-only screens. `ops/license.py backup-keys` writes the licence and Master link keys, age-encrypted to the backup recipient, to stdout only (never a terminal).
- *26 Dec, batch 1 review (Gabriel)*: (1) **`ops/license.py issue` refuses a real client's plan licence unless every price term of the plan is given explicitly with `--term` and is above zero** (Flow: `unit_price`, or `flat_monthly_charge`, or `rent_fee_percent` plus an explicit `rent_fee_minimum_per_unit` that may be 0; Annual: `annual_price`; Own: `licence_fee` and `annual_maintenance`); the built-in and platform defaults do not count, staging may use them, and the check runs before the key is opened. (2) **LAWMA starts off for a newly provisioned estate** (Flexsource switches it on per client): provisioning creates the new estate's Estate Settings with `NEW_ESTATE_VALUES` (`lawma_enabled: 0`); the DocType default stays on, so every existing estate keeps what it has and re-running provisioning changes nothing. (3) Admin names resolve by the operators' **hosts files** (`ops/stack.sh admin-hosts`, a new line per client after provisioning); a resolver line is optional. With `admin-enforce` on, admin work from outside the LAN goes through Tailscale. (4) Deprovisioning ends with the R2 backups and personal data deleted after the contract's retention period (NDPA); the ledger's financial rows stay. (5) The signing-key backup file is kept on the Mac and on one separate machine or an encrypted USB drive; the backup age key itself is in Apple Passwords, never together with the file.
- *26 Dec, the gate on a licence hold (Gabriel, Q62)*: **changed from manual verification to normal operation.** On a licence hold the gate keeps verifying already-issued codes and logging entries; issuing new codes and the staff tools stay blocked as before, and notices stay stopped. In code: the four gate methods (`lookup`, `check_in`, `exit_check`, `record_departure`) join the hold allow-list in `licensing/enforce.py`; the manual mode (`licensing/gate.py`, `gate_manual`, the page's manual form, `MANUAL_GATE_TEXT`) is removed. An empty credit never touched the gate and still does not. Tests: `TestTheGateOnHold`.
- *26 Dec, later notes (Gabriel)*: (1) **Before go-live, rehearse once each, after the phase 5 merge**: Scenario A (an in-place `restore`) on demo-estate and `restore-hooks --replace` on a throwaway volume; record both in the runbook, section 9. (2) **`squad_transaction_ref` stays as it is for now.** It is the column that holds the payment gateway's own reference on Gateway Transaction and Gateway Event (also in the unique index `unique_gateway_squad_ref` and in `payments/processing.py`); its label already reads "Paystack reference". **Rename it in a future migration** (a column rename with the index, the two DocTypes, the processing code and the report), when there is a quiet window and a backup: nothing depends on the old name being wrong, so it is not urgent. (3) The Squad-era number card and the old "Estate Accountant" workspace are removed (patch `retire_squad_workspace_leftovers`); tests now check that no desk reference is dead.
- *26 Dec, decisions after the batch 2 review (Gabriel)*: (1) **A President's own request** is approved by a second Estate President; if the estate has only one, an Estate Administrator may approve it **with a mandatory reason**, recorded in the request (`decided_as`: "Estate Administrator, for the President"), written to the Master action log and e-mailed to Flexsource (`estavo_alert_email`); the approver is always a different person from the requester, also when one person holds both roles; the Administrators are notified of such a request. (2) **A renewal confirmation** is e-mailed from billing@ to the Finance Office and the President through the client's own site, right after `renew-paid` renews: "Your licence is renewed until <date>" (Annual) or "Maintenance renewed until <date>" (Own), with the `FLX-` invoice and `RCT-` receipt numbers; a failure to send is told to Flexsource once and never undoes the renewal. (3) **Bank details**: `bank_name`, `bank_account_name` and `bank_account_number` are platform settings with the VAT keys' audit rules (dated, append-only), entered by Gabriel with `ops/tenant.py platform-setting` and never in code, fixtures, tests or documents; applied from the day set; the client's `/subscription-credit` page shows them in a **Bank transfer** box with its own reference `<short_code>-LIC` as the narration, and says to contact Flexsource until all three are set. (4) **The ten gate and guard fields** are not hidden: in the form's own `field_order` they sit in the level-0 *Access codes* section (an earlier reading by array order was wrong); a test now guards that no level-0 field sits in a section whose break needs a higher level.
- *26 Dec, one pause for a lapsed licence and an empty credit (Gabriel, replacing the earlier entry of the same day)*: a hold (lapsed Annual term, Own maintenance unpaid, or no valid licence) and an empty credit are **one pause**. It pauses the estate's **staff tools** and **nothing a resident or a guard does**: sign-in, bills, online payment, receipts, **new visitor codes**, the gate's verifying and logging, and the resident notices (invoices, reminders, check-in notices) all carry on, and every scheduled job runs. This replaces Q62's block on new codes and the 19 Dec rule that muted notices (open decision 6). **The payment cut-off at E − 7 is removed**: `State.payments_open` is always true, and the cut-off stage is only the start of the warnings. What the cut-off had protected: nothing a webhook could lose (those are recorded in every stage) and nothing in the money flow (a client's payment settles to its own subaccount; Flexsource's share is the sweep, taken from that payment); it was commercial pressure, and one DVA rule. **DVAs** are no longer deactivated (decision 5 is superseded; DVAs stay switched off); `sync_dvas` only reactivates an account an earlier version deactivated. Built: the notice-muting machinery (`before_job`, the Email Queue hook, `notices_stopped`, `receipt_on_hold`, the scheduler override) is removed; `enforce.before_request` blocks only staff on either pause.
- *26 Dec, `access_code_income_treatment` and `access_code_liability_account` are Flexsource-only (permission level 2; Gabriel)*: whether the Access Code Service charge is owed to Flexsource is not the estate's to decide. Every change is written to the Master action log.
- *26 Dec, nightly backup alert, Auditor reports, help texts (Gabriel's batch 2 and 3 review)*: a nightly run with a failed backup, or one made but not uploaded, e-mails alerts@ (`ops/backup.py`). The Auditor opens the finance reports and Vacant units, Ownership conflicts, LAWMA Defaulters and Income Excluding LAWMA; eight reports that show individuals stay closed to the Auditor and are listed in `auditor/setup.py` (`REPORTS_KEPT_FROM_THE_AUDITOR`) with a test that every report is one or the other. `ops/mail.py` help names smtp.gmail.com and the "Send mail as" aliases; `stack.sh admin-csr` describes the self-signed certificate (there is no CA). Staff two-factor is **not** enforced for estate users (only the Auditor role and operators).
- *26 Dec, 3w-2: WhatsApp metering (mine, per the wallet spec section 6)*: usage is counted on estavo-hooks from Meta's priced status events (`wa_usage`, once per message id, tenants on Flexsource's WABA only), not reported by the site, so it cannot be under-reported. Charged monthly in arrears: billable messages, oldest first, less `whatsapp_allowance_per_month` (Annual 500), each at the rate in force on its own day for its category (`wa_rate_utility|authentication|marketing|service`, dated platform settings that only the Master sets; a rate may take effect from the 1st of the current month), plus `whatsapp_margin_percent` (default 20). Free service conversations are recorded and cost nothing. A category with no rate holds the month back with one alert; it is charged when the rate is set. Each charge's reason names its rate dates. `ops/tenant.py wa-usage <tenant> YYYY-MM` shows a month without posting it.
- *26 Dec, NETAVO Open API v1.0.1 (Gabriel)*: committed beside v1.0.0 and pinned in CI; CI also checks that v1.0.1 removes no path, method, property, schema or response status of v1.0.0. The mock is generated from v1.0.1 and now follows the clarified behaviour (release order and `service.restored`, token errors 400 invalid_scope and 401 invalid_client, bulk 422 versus per-item results, `client.updated` change shapes, webhook health listing), with a test for each. The ESTAVO client is still built at the NETAVO slot (after Rent and go-live); the design is v6 in the project document, and `docs/spec-netavo-integration.md` here (v5) is to be replaced from it.
- *27 Dec, console v2 slice 1: the ops runner and the Actions screen (spec 4.2 as designed; mine for the details)*: `ops/runner.py`, a host process on a private Unix socket (`~/estavo-stack/run/runner.sock`, mode 600) mounted into the backend container, takes only an allow-list of named actions with typed arguments, runs the matching `ops/` command (no shell), signs and checks every request (HMAC-SHA256 with `secrets/sites/runner.key`, 60 s), and asks twice: a preview (the command and a confirmation token tied to the action, arguments, operator and five minutes), then the run. One action at a time; a backup runs as a background job the page follows (the web request would time out at 120 s). Every request, refused or run, is appended to `master-actions.jsonl` (sensitive values masked); a confirmed action is also written to the console site's Master Action Log. Slice 1 actions: platform settings (read, change), backup now, WhatsApp usage preview, alert acknowledgement, staff two-factor reset. **Not yet:** licence issue and renew (they keep the rule that a real customer's licence is signed only when you name tenant, mode and period, so they come with their own confirmation text), payment environment and payee, WhatsApp number actions, module entitlements, the New client flow. **(The deviation from 4.2 in this first cut, the console running inside the shared backend, is closed by the next entry.)** The runner is kept up by a cron watchdog (user systemd does not survive a logout here: linger is off).
- *27 Dec, the console gets its own container (Gabriel's decision, before the runner is started)*: tenant sites all run in one backend process, so a key or socket mounted there could be reached by any code in any tenant site. There is now a second backend service, `backend-console` (same image, same sites volume, no per-site admin passwords), the **only** container that mounts the ops runner's key (`~/estavo-stack/secrets/runner/runner.key`, read-only; the folder is made by `ops/stack.sh sync`, and a missing folder fails the start instead of being created as root) and the runner's socket folder; neither is in the shared backend. The admin frontend's generated map (`$estavo_backend`, from the registry) sends the console's site, and only it, to `backend-console`; every other site, and the public frontend, go to the shared backend. Defence in depth: (a) CI tests that server scripts are off on a tenant site, that only platform roles can create or change a Server Script, Client Script, Custom HTML Block or use the System Console, and that no estate role can be given System Manager, Script Manager or the Master role; (b) the runner refuses a request that does not name the console site or lacks the operator's address and a digest of their session, and a confirmation is good only in the session that asked for the preview (the audit trail holds eight characters of the digest, never the session); (c) the staff two-factor reset asks, at confirmation, for the operator's own current 6-digit code, checked on the console against their own authenticator (five wrong tries lock it for 15 minutes; a code works once); the runner will not confirm that action unless the console says the code was checked. A stolen session alone cannot reset anyone's sign-in; a stolen key would still be enough to ask the runner, which is why it lives in one container only. `check_stack.sh` verifies the container, the route, and that the shared backend cannot see the key or the socket.
- *28 Dec, Rent R2a: leases and their documents (mine for the details; rent spec sections 4 and 5)*: new doctypes **Lease** (unit, dates, frequency, rent per period, lead and grace days, renters, guarantor, the recorded-only deposit and fees, links to the lease it renews), **Lease Renter** (the first renter is the lead, who is billed), **Lease Document** and **Lease Change Log**. Rules, all tested: the unit must be lettable; the estate offers the frequency (new Estate Settings switches, default quarterly, half-yearly and yearly on, monthly off); one invoice never covers more than 12 months; lead days default by frequency (7, 14, 21, 30); **one live lease per unit on any date** (Active, Expiring and Notice served may not overlap; a Draft may, and is checked when it is activated); the status changes only through the lease's own actions; **after activation** the unit, dates, frequency and rent are not edited on the form: dates and frequency change through *Change terms* with a reason and a log line, the rent only through a rent review (R4). **Activation** needs the signed agreement uploaded (an estate switch, on by default) and is done by the President, Administrator or Estate Office. **Renewal** is a new linked Draft; the old lease becomes *Renewed* when the new one is activated (the old term is never changed). A daily job shows Active leases as *Expiring* inside a window (monthly 14 days, quarterly 30, half-yearly 60, yearly 90) and as *Expired* the day after they end unless renewed; scheduled work goes on whatever the licence. A unit's occupancy now follows its leases (Occupied, Reserved, Notice served, Holding over). **Documents** are private, typed and versioned: an upload of the same type supersedes the earlier one and never overwrites it; nothing is deleted; **a renter's ID document is visible to the President and Administrator only**, in a form and in a list. **Registration, the verification interface and data protection are R2b.** **A fault found on the way and fixed with it:** `services.has_permission` answered None when a service was on, and Frappe reads None as a refusal, so a document of any switched-on service (access codes, gates, fines, levy runs, ...) was refused at document level for everyone but the lists; it now answers True when it has no objection, with a test that goes through Frappe's own check.
- *29 Dec, Rent R3 remainder (mine): rent fees on offline rent wait for the real fee terms*: the ledger already has the `rent_fee_offline` debit kind, but nothing produces it. A month-end debit for rent recorded offline needs (1) the site to report the month's offline rent receipts to estavo-hooks (staff-recorded Payment Entries against Rent invoices, late fees excluded), counted once per payment by its name, and (2) real values for `rent_fee_percent` and `rent_fee_minimum_per_unit`, which are still placeholders and whose minimum-per-unit rule for offline rent is not defined (per unit per month? per payment?). I will not build a charge on placeholder prices. When Gabriel sets the real terms and says how the minimum applies, it is a small slice: a signed monthly report from the site, an append-only table in hooks, and the debit in the month-end job. Until then offline rent is recorded and settled normally and costs the client nothing in licence credit.
- *29 Dec, Rent R3d: late fees on overdue rent (mine for the details)*: Estate Settings section **Rent late fees**, all off by default: on/off, flat amount or a percent of the rent still owing, repeat monthly, and the most fees one period can collect (default 3, used only when repeating). **When:** the first fee the day after the due date plus the lease's grace days (the day the period turns Overdue); with repeat on, one more each month it stays unpaid, up to the cap. **What:** each fee is its OWN invoice to the lead renter (charge kind Rent, item *Rent late fee*, booked to Rent Payable to Owners like the rent, because late fees go to the payee), flagged `rent_late_fee` and linked to its period; it is never added to the rent. A percent fee is taken on the RENT invoice's outstanding amount at that moment, so there is never a fee on a fee (the ESTAVO fee no longer exists on renter invoices). **Waivers:** `invoicing.waive_late_fee` (President, Administrator or Finance Office, with a reason) cancels an UNPAID fee (a part-paid one cannot be waived); above the estate's waiver threshold it goes to the Estate President through the existing approvals (`gate_submit`: the first call sends the request, the same call succeeds once it is approved). A waived (cancelled) fee still counts toward the period's cap, so it is never raised again. A late fee is paid like rent (oldest first, so the rent settles before its fee), online through the same rent purposes. Not yet: the owner-statement lines for fees.
- *29 Dec, Rent R3c: paying rent online to the building's payee (mine for the details; accounting is Q66)*: **estavo-hooks:** a payment request may carry `payee_building`; hooks then takes the subaccount from ITS OWN record of that building's payee (never from the site: a site-sent code is ignored), refuses with 409 when the building has no active payee (and, on live, a payee still awaiting verification), skips the estate's own-subaccount requirement for it (the licence and key checks stay), and records the code per reference in a new append-only table `rent_payments`, so a later change of payee never moves a started payment. Verify and the webhook's subaccount check use that record: a rent payment paid into any other subaccount, and an ordinary payment paid into a building's payee, are both refused as a mismatch. The sweep group (percent_of_rent) names the payee as the client's side, so only the share falls to the main account. **Site:** rent has its own purposes, `rent` (all that is owed) and `rent_part` (a part, from the minimum custom amount up); they appear on the pay screen only where the building's payee is active, fill rent invoices only, oldest period first, and never touch estate dues (and estate dues never touch rent). **No surcharge on rent** (mine): the renter pays exactly the rent, and Paystack's fee is borne by the payee's subaccount. A renter's units for paying are the units of their live leases (`units_of`). The Payment Entry settles the rent invoice as for any payment; one journal entry per session then moves the amount from the Paystack clearing account to Rent Payable to Owners (so the estate holds none of it); `book_shares` skips rent. An offline rent is a normal Payment Entry and stays owed to the owner on the books. Not in R3c: the pay link for a rent invoice by e-mail or WhatsApp (the renter pays from the portal), the owner statements, late fees.
- *29 Dec, Rent R3b: rent invoices and the state of each period (mine for the details)*: `rentals/invoicing.py`. **Daily job:** one Sales Invoice per Scheduled row whose due date minus the lease's `invoice_lead_days` has come, to the lease's lead renter, for a live lease in an estate with rentals on; idempotent (a row with an invoice is never invoiced again; the row is read under a lock), one row's failure is logged and never stops the rest, one period per invoice (so never more than the yearly frequency's 12 months ahead). The invoice is rent only: **no ESTAVO fee or VAT line** (spec 8 was replaced by the licence credit's sweep). It is booked to a new LIABILITY account **Rent Payable to Owners** with its own `Rent` item and item group, not to estate income (mine: rent is the owners' money; the account is made like LAWMA's). New Sales Invoice charge kind `Rent` and field `rent_schedule`. **Rent stays out of the estate's online payment until R3c:** `sessions.open_invoices` and the pay screen drop Rent, because rent goes to the building's payee subaccount, not the estate's (the payee routing, the allocation order and the pay link for rent are R3c); staff record an offline rent as a Payment Entry, and the existing allocation (oldest first) and advance-credit settlement treat a rent invoice like any other invoice. **Row status** follows the invoice each day: Paid, Part paid, Overdue (outstanding after the due date plus the lease's `grace_days`), Invoiced; a cancelled invoice marks its row Stopped (otherwise it would be invoiced again at once). The renter gets a plain e-mail (no pay link yet). Late fees, waivers through approvals and the monthly levy lines on a rent invoice (spec 6) are not in R3b. A test note: a first call creates accounts and groups, which commits in Frappe, so the invoicing tests make them first and end earlier runs' leftover leases on the shared test site.
- *29 Dec, Rent R3a: the rent schedule (mine for the details)*: new doctype **Rent Schedule** (rent spec 6): one row per period across the term, made when a lease is activated by `rentals/schedule.py` (`rebuild`, idempotent, the one function that changes rows). Periods are counted from the lease start date each time (never chained), so a start on the 31st does not drift; rent is due on the first day of the period; a row has lease, unit, sequence, period start and end, due date, rent, status (Scheduled, Invoiced, Part paid, Paid, Overdue, Written off, **Stopped** (mine: a period that will not be billed because the lease ended first)) and invoice. **No proration, so a term must be a whole number of periods:** activation, and an extension through Change terms, are refused with the end dates that fit; a lease that ends EARLY keeps the period it is in (billed in advance) and its later periods become Stopped (and come back if the end is moved out again). A row with an invoice is never changed or stopped, and once any row is invoiced the start date and frequency cannot change (the anchor). Rows are never deleted. The daily lease job gives a live lease without rows its schedule. Read-only to every role; in the Rentals service's doctypes and the auditor's read-only list. R3b follows: the daily invoice job and the Rent item, the payment routing to the building's payee, allocation, Overdue and late fees.
- *29 Dec, the clickthrough opens guest pages; known pitfalls (Gabriel's follow-ups; mine for the details)*: `docs/known-pitfalls.md` lists the lessons that have bitten us, each with its rule and the check that catches it; A10 says to read it before each deploy and add to it when something new bites. The clickthrough now also opens, on the PUBLIC site name, the pay link, the notice link and the rent registration link (real links, made on the staging site by `ops/tenant.py page-links` into a file in the report folder, never printed; on a demo estate it also makes the demo notice, a lettable unit and a demo invitation they need), the login, gate and resident-portal addresses as a guest, and a wrong token for each (404 or 410, never 500). Each must answer as expected, show its own text, show no server-error text and raise no script error; `check_stack.sh` reads the report and fails the deploy on any failure. **Not covered in the browser:** the resident and renter homes, because the check account is admin-only and a resident sign-in would mean a login link; they stay covered by render tests in CI (`portal/test_resident_pages.py`, `rentals/test_apply_page.py`), and a renter portal page gets its render test in the change that builds it (`known-pitfalls.md` says so). Tests: `test_demo_seed.TestPageLinks` renders each made link through Frappe's renderer.
- *29 Dec, Rent R2b tail: ID image retention; NIN metering waits for the provider (mine for the details)*: **Retention (rent spec 17.4):** an approved renter's ID images are deleted by the daily job 12 months after the end date of their LAST lease, when every lease of theirs is Expired, Ended or Renewed and none has a dispute open; the NIN result, the matched name and the application stay (they are kept with the lease records). My addition: an approved applicant who never got a lease loses the images 12 months after approval, because the purpose is gone. A lease gets `dispute_open` and `dispute_note`, set and cleared only by `leases.set_dispute` (President, Administrator, Estate Office; a note is required; logged in the lease's change log). The Renter Application records `id_images_deleted_on` and a comment. The lease's end is its `end_date` until R5 adds an actual exit date. **NIN metering is deferred, not dropped:** a site must not be the one that counts a charge against Flexsource's credit (WhatsApp is counted on estavo-hooks from Meta's own events for that reason), and no real provider exists yet (the test provider costs nothing; the choice waits on the Monnify sign-up, Q57). When a provider is chosen, the NIN check goes through estavo-hooks (which holds the provider key and counts each billable call once by the provider's reference) and is charged in arrears like WhatsApp: the provider's rate plus a margin setting. Until then no NIN check can be billed because none is real.
- *28 Dec, the service-document fault: since when, and what now stands against it (Gabriel's three points)*: **Since when:** from the first commit of the Services and modules switches, **phase 5r, 18 Dec** (8a89a6f), not phase 5 (26 Dec). `services.has_permission` answered `None` for "no objection"; Frappe's `has_controller_permissions` returns a refusal for any falsy answer, and it reads the same on the two Frappe tags we have pinned (v16.61.0, v16.67.0), so it was never a Frappe change. For ten days a *document* of a switched-on service (an access code, gate, fine, levy run, access hold, move-out, and later the Rent doctypes) would have been refused when opened, while lists (which use `permission_query_conditions`) worked. It went unseen because the tests called the hook directly and nobody opened a record: the demo estate held none, and the rent portal has access codes and fines off. No customer record was changed. **What stands against it now:** (a) `estate_ops/test_service_documents.py`, run in CI: for every doctype of every service in the catalogue, every role with a plain read on it opens a record through `frappe.has_permission` with the service on, nobody opens it with the service off, a user with no role is refused, and no `has_permission` hook registered in `hooks.py` may answer `None` (checked: with the old line put back it fails three ways). (b) `demo_seed.seed_service_records` puts one of each in the demo estate (a gate, an access code used and one unused, a proposed fine, a draft levy run, an access hold, a move-out request, a draft announcement); nothing is sent, and it is idempotent and tested. (c) `ops/clickthrough.sh demo-estate.flexsourceltd.com` now opens one record *form* of each in a real browser and exits 1 if any is refused or missing; it is a step of every release (A10), and `check_stack.sh` fails if its report is missing, older than the code on the host, or has a form that did not open. **CI on main:** it ran green on 33982a8 (the 404 change and this fix) and on the commits before it.
- *28 Dec, Rent R2b-1: renter registration, the backend (rent spec 17.3, 17.4, 17.8; mine for the details)*: new doctypes **Renter Application** (with child **Renter Consent**), **Renter ID File** and **Renter ID View**, and four Estate Settings (guarantor required, on; the primary owner must agree, on; NIN provider, `Test`; privacy notice version). **Invitation:** staff invite a person to register for one lettable unit; the link is random, stored only as a hash, valid 7 days, spent on submission; a wrong, expired or spent link gets the same plain refusal. Invitations go by e-mail only for now (WhatsApp waits for the rental templates, Q12). **The one-time code** (10 minutes, 5 wrong tries, single use, 5 per hour) must be confirmed before anything is saved; it is delivered by e-mail today through one seam (`deliver_code`) that the phone channel replaces, so the renter's *phone* is not yet proved by it: a decision I made to keep moving, to revisit with the WhatsApp templates. **Submission** checks the fields, an adult, 11-digit NIN, the guarantor when the estate requires one, and the consents: tenancy processing and NIN verification are required, contacting the previous landlord and guarantor when either is named; each consent is stored with its time, the IP address and the privacy-notice version. A field outside the list is dropped. **NIN verification** is behind a provider interface (`rentals/verification.py`): a provider only looks the NIN up; the comparison (Match, Partial match, No match, by name words and date of birth) is ours, so every provider is judged alike. Only a Test provider exists (its first NIN digit decides the outcome, so every case is demonstrable) until you pick Monnify or Dojah. The NIN is kept encrypted only until the provider answers, then erased; afterwards the last four digits, the result, the reference, the date and the matched name remain. A provider that is down leaves "NIN check pending", retried daily; an application is never approved on a pending check, and a No match needs a reason. **ID images** are private files attached to Renter ID File, which no estate role can read at all: they are served only by `view_id` to the President and Administrator, and every view is logged. **Review:** Submitted, Under review, then Approved or Rejected with a reason; with the owner's agreement on, staff approval passes to the primary owner (e-mailed) and only that owner can decide; approval makes the renter (a Customer and a Contact, reusing an existing Contact with the same phone). The status moves only through these functions. **Retention:** a rejected application is deleted with its images 90 days after the decision. **Not yet:** the registration page and the owner's screen (R2b-2), per-check metering to the client's credit, retention of approved renters' ID images 12 months after a lease ends (needs the lease link), and WhatsApp.
- *28 Dec, Rent R2b-2: the registration page and the owner's screen (mine for the details)*: **`/rent-apply/<token>`** is one page in three states (confirm the code; details, ID upload and consents; done with a reference). It has no session, opens only that application, and a wrong, expired or spent link shows the same plain 404 page. Every form posts to one guest endpoint (`rentals/apply_page.act`) and a refusal comes back as a plain line on the page, never an error screen. The privacy notice sits on the page: the client is the data controller, Flexsource its processor, the purpose, what is collected, who sees it, the 90-day and 12-month retention, and the renter's rights, with the notice version recorded in each consent. **`/my-estate/applications`** is the primary owner's screen: it lists only applicants waiting for that owner's agreement (name, occupation, household size, guarantor, identity-check result and the office's note), and carries no phone, e-mail, address, date of birth, NIN digits or ID: the owner approves or rejects (a reason when rejecting). A landlord who is not the primary owner sees nothing. The legal text of the notice is the client's to vet (rent spec 17.8, decision 3); the wording here is a plain default.
- *28 Dec, the checks stop using Master links (Gabriel's break-glass point; mine for the details)*: `check_stack.sh` and the clickthrough minted a Master link per tenant per run, so alerts@ mailed "Master link used" several times a day and taught the operator to ignore the alert that matters. **Now:** they sign in as the tenant's **check account** (`estavo-check@estavo.example`, a System Manager, so admin-only: refused on the public path, accepted on the admin channel), which exists only on staging tenants: `estate_ops.check_account.apply` (after migrate) makes it on a staging site, never makes it elsewhere and disables it if found; `ops/tenant.py check-account <tenant>` refuses a customer tenant, makes the password on the host, keeps it in `secrets/checks/<site>.check` (mode 600, outside what the shared backend mounts) and gives it to the site on standard input, never on a command line or the screen. A customer tenant gets no desk session from a check: `check_stack` reads it through `bench`, read-only. **Master links are unchanged for people:** every use still e-mails alerts@, with no exemption by reason text or source address, and a test fails if any check script calls `master.py open|link` or the alert code mentions an exemption. **What the checks no longer prove, and where it is proved instead:** `check_stack` used to assert that a Master link is refused on the public path and cannot be used twice; those are Master-link properties and are covered by tests in CI (`test_admin_channel`: refused on the public path before it is read; the new `test_master_link_alert`: a link works once, and every use raises the alert whatever the reason says), while `check_stack` asserts the equivalents for the check account (refused on the public path, a session that is refused on the public path and on the other tenant, sees only its own Company).
- *27 Dec, platform settings: what is shown, what is refused, who is recorded (Gabriel's findings from testing the console)*: (1) **In force.** The platform-settings view (the CLI, which the console's \"Show the platform settings\" action runs, and the console's Platform screen) computed every key at the first of the month, so the bank details, set on the 26th, showed as empty; the Bank transfer box, statements and invoices were already right (each asks for the day it needs). `snapshot(ledger, month, today)` now shows the VAT keys for the billing month (they change only from the 1st of a month), and the tax number, the bank details, the WhatsApp rates and the dollar rate as of today, as they apply from the day set; every setting is listed with the day its value applies from, on the Platform screen and in the Actions output. (2) **A change that changes nothing is refused** (\"already yes from 2027-01-01: nothing to change\"), compared with what will be in force on the change's own day (a value already set for a later date counts), in the console and in `ops/tenant.py platform-setting`. The no-op row of 27 Dec stays: the history is append-only and it changes nothing. (3) **By.** A change made from the console records the operator's e-mail (the runner passes `--by`); a change from the shell records the host user. Entries 1 to 4 of the history (the tax number of 24 Dec and the three VAT defaults seeded that day) say `frappe`: they were made inside the hooks container before `ops/tenant.py` passed the host user, and history is not edited. Every `ops/tenant.py` call to the hooks command line now passes the host user (`ESTAVO_OPERATOR`), which the command takes as its default for `by`, so nothing is recorded as `frappe` again; an explicit `--by` wins. (4) Values are shown as a person reads them (GTBANK, yes or no, \"not set\"), never as JSON, and the page's note now says changes can be made on the page or with `platform-setting`.
- *27 Dec, Rent R1b: the payee box (mine for the details)*: a rental building's rent is paid to ONE Paystack subaccount per building per environment, made through estavo-hooks (the only holder of the Paystack key). Staff (Estate President, Administrator or Finance Office) pick the bank from Paystack's list (`GET /v1/banks`, cached 12 hours), the bank says who holds the account (`POST /v1/payee/lookup`, creates nothing), and the person types that name back to confirm it is the owner's account (case, spaces and punctuation ignored); only then is the subaccount made (`POST /v1/payee`, percentage charge 0, as for the estate's own). The full account number lives only in the platform ledger (`building_payees`, append-only, latest row current, like `subaccounts`); the site keeps the account name and the last four digits on the Building and one `Building Payee Change` line per set or change (who, when, before, after, reason; never deleted). A change needs a reason and makes a NEW subaccount, so a payment already started keeps the one it began with and only later payments use the new account (R3 records the subaccount code on the payment when it is initialised). The same account twice is refused; test and live are kept apart; a site reaches only its own client's buildings. Where Paystack's KYC still refuses new subaccounts the person is told Paystack's own reason and nothing is saved.
- *27 Dec, Rent R1b follow-up: a payee change is a request for the President (Gabriel; before R3)*: setting or changing a building's rent payee redirects rent, so it no longer takes effect when a staff member saves it. It creates an Approval Request of the new kind *Rent payee* for an Estate President (never the requester; a President's own request follows the existing rule: another President, or, where there is none, an Administrator with a reason, told to Flexsource). The staff member still picks the bank and confirms the bank's account name first; the subaccount is made only when the request is approved, and if estavo-hooks or Paystack refuses then, the request stays pending with the reason. The full account number waits with the request in Frappe's encrypted password store and is erased on approval (it then lives only in the platform ledger) and on rejection. **Owner check:** if the bank's account name matches none of the building's active owners (the same words, or all words of the shorter name, two at least), a reason (\"managing agent\", ...) is required and the request carries a *Warning* field the approver sees. **Telling the owner:** on approval the building's primary owner is e-mailed the account name, the bank, the last four digits, who asked and who approved (the Building Payee Change log records both people too). WhatsApp for this notice waits for the rental template set: nothing goes to Meta without Gabriel's template approval (Q12), so it is e-mail only until then. The B chapters describe this when rentals are documented.
- *25 Dec, console v1 (Gabriel's queue)*: the console's read-only screens are `/console` (every client with environment, licence status, plan, prepaid credit, target and open alerts, and Open), `/console/client?id=` (licence fields, the credit and its latest entries, statements, renewal invoices and receipts as PDF downloads, alerts) and `/console/platform` (the VAT settings and their history, the platform's books for the month, every open alert). **The console's own path to estavo-hooks** (the "authenticated path" 24 Dec asked for): its own credential, one random token per console site (`ops/console.py hooks-credential`, also run by `create`; never printed), accepted only for the console site's name, and only for `/v1/console/*`, which only reads. A tenant's credential gets 401 on those views and the console's gets 401 on every tenant endpoint, so neither can do the other's work (tested). The console holds no Paystack key and no signing key and posts nothing. A hooks outage shows as a message on the page with the client list still drawn. Documents are proxied from the stored snapshots, with the client id, period and number validated before anything is asked. The rate table, the backup/health panel and the cross-client Master Action Log are not in v1: they say Coming (3w-2 and console v2, which need the WhatsApp metering and the host health file). Operators see the credit in naira under the name "prepaid subscription credit".
- *19 Dec, 2 (Gabriel)*: WhatsApp numbers are unique platform-wide by id and by E.164 number; they move only by the assign/release/transfer commands, which log both sides; reusing a released number needs `--confirm`; estavo-hooks routes a doubly claimed number to nobody. A registry `phone_number` is now required with every `phone_number_id`, so both can be checked. The history is per tenant file plus `platform.yaml`, so it survives a tenant file being removed.

Open:
1. **Generic template wording** (section 5): approve the template set before it is submitted to Meta. Draft for review: `docs/whatsapp-template-set.md` (19 Dec), with six points to decide.
2. **Rental tenant's WhatsApp** (section 5): whether phase 2 must come before go-live; Gabriel confirms with the client.
3. **To ask Paystack**:
   - how a refund on a split transaction is split between Flexsource and the estate;
   - whether BVN is mandatory for DVAs in our case;
   - whether `transaction_charge: 0` is accepted.
4. ~~**Origin protection for estavo-hooks** (4.1)~~ **Settled 19 Dec (Gabriel): (a) proxied**, see the decision log. `hooks.flexsourceltd.com` stays orange-cloud; the webcontrol VPS firewall admits only Cloudflare to NPM, so estavo-hooks trusts `CF-Connecting-IP` from NPM (`ESTAVO_NPM_ADDRESS=100.67.133.46`).
5. ~~**DVAs at the licence cut-off**~~ Decided 19 Dec (Gabriel): deactivated at the cut-off, reactivated on renewal (section 6).
6. ~~**Billing and payments during hold** (9.2)~~ **Settled 19 Dec (Gabriel): (a) keep 9.2**, with the payment receipt as the one notice allowed during hold; see the decision log.

## 14. Phases and estimates

Working days of build and test. Phases are built one after another without pausing, each reported once when it is done. **Order (Gabriel, 19 Dec evening): (21 Dec: 3w-1 goes after the merges of 6, 4, 5r and 7 and before console v1; 3w-2 with console v2; 3a is superseded) 3b → A + S (admin channel and SSO) → 8 v1 → 8 v2 → rentals R1–R6 → rental go-live, with phases 4, 5r, 6 (+ the 01:30 backup cron), 7, 2, 5 and 3a merged as their suites pass.** Phases 0–3 and 3b are merged.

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
| 12 | ~~3a~~ | ~~**Technology Service Fee** (9.3), on the split path built in phase 3: fee line and per-charge basis, fee-first allocation per invoice, fee as `transaction_charge`, offline fees owed and the monthly statement, unpaid-fee restrictions, refunds reversing both legs; tests. Refund allocation waits on Paystack's answer | 7–9 d |
| — | R | **Rent module** ([`docs/spec-rentals-module.md`](spec-rentals-module.md)): queued after the Paystack test/live work (3b); phases and estimates to be planned and reported before building | — |
| — | 8 | estavo-master console (4.2): not yet scheduled; until then ops commands | about 6–8 d |

Total: about 68–89 working days, or 61–80 without 3a, plus the Master console.
- **Phase 4** is 6–8 d, down from 8–10: delete, don't relocate, and no seed that keeps an old look.
- **Phase 5** is 7–9 d, down from 9–12: no grandfathering, and garbage collection is a straight rename with no data to carry over.
- **Phase 1a** is 7–9 d, down from 8–10: no existing tenants to license before the release, and no other host.
- **Phase 1b** is 10–13 d, up from 9–12: the signed Master links, impersonation and the Master Action Log, with no migration of existing admins.
- **Phase 3** is 9–12 d, up from 8–10: subaccounts, the split, recording both shares, DVA routing, the IP checks and the platform ledger replace the simpler clearing and payout path.
- **Phase 3a** is 7–9 d, down from 13–17: the split mechanics move into phase 3, and it is no longer parked.

**Added 19 Dec (Gabriel; specified here, no code yet)**:
- **1a follow-up, licence hold tests** (decision 6 settled: (a) plus the receipt exception; built on `feature/phase1a-hold-receipts`), about 1 d. Tests that on hold: the unit-suspension jobs are skipped and run again after renewal with no manual step; the billing and payment jobs keep running; an invoice raised during hold sends nothing; a payment during hold (recorded by the Master; the webhook path in phase 3) is posted **exactly once** and its receipt is sent, at once; every other notice stays suppressed and the exception ends with the receipt.
- ~~**3 follow-up, estavo-hooks behind Cloudflare**~~ **Done 19 Dec**: decision 4 as corrected. estavo-hooks trusts `CF-Connecting-IP` from NPM's address only; `X-Real-IP` is ignored. `ops/cloudflare_ranges.py` checks Cloudflare's list for the yearly review of the VPS firewall. Tests: from NPM, a Paystack `CF-Connecting-IP` passes and any other address gets the 404; from NPM without the header, the request gets the 404; from any other peer the headers are ignored.
- **3b, Paystack self-test, KYC-pending test payments, test/live separation** (section 6; Gabriel 19 Dec), about 4–5 d in total, built in this order:
  1. the "Test Paystack" button with the signed self-test webhook through Cloudflare and NPM, its nonce, the per-check report and the Master Action Log entry: about 1.5 d;
  2. test payments without a subaccount on staging tenants (the flag, the guards, the "split skipped" record, a real test-mode payment end to end): about 0.5–1 d;
  3. test and live separated (two key files and `ops/tenant.py paystack-key`, the tenant environment and its Master-only switch, per-environment subaccounts, DVAs and ledger rows, the two webhook paths and the retired phase 3 path, the environment in the signed forward, the site's checks; tests for every refusal and cross-environment case): about 2–2.5 d.
  No tenant is switched to live before step 3 is merged with its tests green.
- **3c, Pay with Transfer on our page** (section 6; Gabriel 20 Dec), about 2–2.5 d: hooks `/v1/transfer` (Charge API, subaccount, charge and bearer as for checkout, no-subaccount test mode, the environment checks of 3b), the site's transfer session (account shown on the pay page and pay link with amount and countdown, "I've paid" and polling, expiry, mismatch kept for the right transfer), cards-only checkout, the DVA path left off, tests for each of those and for the cross-environment refusals: about 2–2.5 d. A real test-mode transfer end to end on staging closes it.
- **3e, payment-configuration safeguards** (9.5; Gabriel 20 Dec), about 1.5–2 d: `/bank/resolve` before a subaccount is created, `split_status` with Master-only edits, the change history, the mismatch alert to the Master, the README section, and the fail-closed tests for the no-split exception. Queued right after 3c.
- ~~**3a, revised for 9.5** (Gabriel 20 Dec)~~ **SUPERSEDED on 21 Dec by 3w** (below). The branch `feature/phase3a-tech-fee` is retired and never merged.
- **3w, the licence wallet** ([`spec-licence-wallet.md`](spec-licence-wallet.md); Gabriel 21 Dec; plan in [`plan-licence-wallet-3w.md`](plan-licence-wallet-3w.md)), about **21–27 d** (with the three plans, Flow, Annual and Own): **3w-1** (licence fields incl. `plan`, the wallet ledger in hooks, the sweep, unit counting and the true-up, the monthly jobs, wallet-driven grace and hold, statements and the VAT invoice, the client's wallet page, the Annual renewal and Own maintenance invoices, integration in test mode) 19–24 d; **3w-2** (WhatsApp metering and the rate table; needs phase 2 merged) 2–3 d. It must be done before any live client. Rentals R3 shrinks by 2–3 d (no fee modes or VAT lines). Proposed place: after the merges of 6, 4, 5r and 7 and before console v1; 3w-2 with console v2.
- **A, the admin channel** (4.3; Gabriel 19 Dec), about 4–5 d, queued right after 3b:
  1. the admin frontend on `ESTAVO_ADMIN_BIND:8044` (compose service, nginx template, map from the registry, TLS from the internal CA, the refusal to bind 0.0.0.0), the header cleared on the public frontend: about 1 d;
  2. Frappe's channel check and the guards (logins, email links, resets, API keys, Master links, impersonation, channel-bound sessions) for the admin-only accounts: about 1.5–2 d;
  3. `ops/master.py` admin URLs, `ops/stack.sh admin-hosts`, the dnsmasq line, the secret and CSR commands: about 0.5 d;
  4. tests and `check_stack` on both channels (Master login refused on the public host and accepted on admin, a forged header on the public host stripped and refused, a wrong secret refused, an admin session replayed on the public host refused, estate users unaffected on both): about 1–1.5 d.
- **S, single sign-on for operators** (4.4; Gabriel 19 Dec), about 4.5–5.5 d, with A:
  1. the console site, the operator role profile with enforced 2FA, the OAuth provider and a client per tenant site: about 1 d;
  2. the tenant sites' OIDC client (code flow with PKCE, ID-token checks, admin channel only, the Master session carrying the operator, the identity in the Master Action Log): about 1.5–2 d;
  3. provisioning (Master account with no password, the OAuth client and its secret), break-glass alerting, 8-hour sessions and Revoke: about 1 d;
  4. tests: about 1 d.
- **8 v1, the Master console, read-only plus Open** (4.2), about 5–7 d:
  - clients;
  - licences;
  - payments (environment, subaccounts, the platform ledger and fees from estavo-hooks);
  - WhatsApp numbers;
  - backups and health (from the host-written file);
  - the Master Action Log across clients (read from each site with a service credential);
  - Open (SSO).
- **8 v2, the Master console, actions** (4.2), about 8–10 d:
  - the ops runner (host service, allow-list, Unix socket, confirmations, logs): about 2 d;
  - the actions (licence issue and renew; payment environment, subaccount, payee and fee mode; WhatsApp assign, transfer and release; module assignment to signed entitlements; backup now; revoke operator): about 4–6 d;
  - tests: about 1.5–2 d.
  - **It needs phase 5 (catalogue and entitlements) merged for modules, and phase 2 for WhatsApp.**

**When the rental tenant could go live, in the order of 19 Dec evening** (A + S 8.5–10.5 d, console v1 5–7 d, v2 8–10 d, the merges of the already-coded 4, 5r, 6 and 7 about 3–5 d, rentals R1–R6 19.5–26 d): about 44–58.5 working days from Monday 21 Dec 2026, that is **between 23 February and 18 March 2027** (Nigerian holidays counted, including Good Friday and Easter Monday; no waiting between phases). With console v2 after go-live: 11 Feb – 2 Mar. With v2 after go-live and only R1–R3 before it (Q25): 1–12 Feb. The paragraph below is the earlier estimate, kept for the record.

**Updated 21 Dec for the licence wallet (3w)**: 3w adds 21–27 d before any live client and R3 shrinks by 2–3 d, a net +18–25 d on the 44–58.5 above: about 62–83.5 working days from Monday 21 Dec 2026, that is **between 23 March and 28 April 2027**. (Phase 3a, which was after go-live, no longer exists.) The proposed order is in [`plan-licence-wallet-3w.md`](plan-licence-wallet-3w.md).

*Earlier estimate (18 Dec order)*: after phase 7, about 46–60 working days from Monday 21 Dec 2026. That is **between 25 February and 19 March 2027**, counting Nigerian public holidays (25 and 28 Dec, 1 Jan, and Eid al-Fitr around 10–11 Mar) but no waiting between phases for review. It also needs:
- the DNS and NPM entries for the tenant domains and `hooks.flexsourceltd.com`;
- Flexsource's Paystack account, with test keys before phase 3 testing and live keys before go-live, its secret key IP-whitelisted to billing-main;
- the rental tenant's Paystack subaccount, created and verified on the dashboard before its first live payment.
