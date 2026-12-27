# A0 · Overview

Applies to: main @ fb6ad5c, 26 Dec 2026  ·  Status: DRAFT for review (batch 3)

## What ESTAVO is
_Status: **Live**_

ESTAVO is Flexsource's estate and rental management platform: one product, run as a service for many separate clients (estates, and later landlords with rentals). Each client has its **own site**, its own database and its own address; no client can see another's data. Flexsource runs everything on one server, **billing-main** (10.100.56.12), which is shared with other production services that ESTAVO never touches.

## Architecture: one bench, one site per tenant, estavo-hooks, the console site
_Status: **Live**_

- **The bench:** one Frappe/ERPNext installation (`estavo-platform` image). It runs one **site per tenant**, each with ERPNext and the ESTAVO app (`estate_ops`), plus the **console site** for operators. Tenants are declared in `ops/tenants/<id>.yaml` (the registry); everything else is generated from it.
- **estavo-hooks:** a small separate service shared by all tenants. It holds the Paystack key, receives every Paystack webhook, keeps the financial **ledger** (payments, the licence credit, statements, invoices) and tells each site what happened. A tenant site never holds a Paystack key (A6).
- **The console site** (`master.admin.flexsource.internal`): where operators sign in once (with 2FA) and **Open** any client's site with single sign-on, and, with console v2, run a short list of confirmed actions (A1). It has **its own container** (`backend-console`): the key and the private socket that let it ask the ops runner are mounted in that container only, so no client site, which all run in the shared `backend`, can reach them. The admin frontend sends only the console's own address there.
- **Entitlements:** what each client may use is a signed list in its site configuration (`estavo_entitlements`), set with `ops/features.py` (A4). Without a valid list a client gets only the base set for its kind (an estate: access codes, garbage collection, levies, fines, move-out, change of ownership and short-let; a rental business: levies) and Flexsource is alerted once. The estate may then switch what it is entitled to on or off in its own settings.
- **The stack:** Docker Compose project `estavo` in `~/estavo-stack` (backend, the console's own backend, scheduler, queues, frontends, database, redis, hooks, the admin frontend). The code is `~/estavo`; the cron jobs run from `~/estavo-cron`.
- **Money, in one sentence:** a resident's payment goes straight to the estate's Paystack subaccount; Flexsource's own share (the sweep) is a small capped part **taken from that same payment**, never added to it, and tops up the client's prepaid **licence credit**, from which the monthly subscription is taken (A5).

## Ports 8042 / 8043 / 8044
_Status: **Live**_

| Port (on 10.100.56.12) | What | Who reaches it |
|---|---|---|
| 8042 | The sites' public frontend (every client's own domain) | NPM, from the internet |
| 8043 | estavo-hooks' public listener (Paystack's webhooks, `hooks.flexsourceltd.com`) | NPM, from Paystack |
| 8044 | The **admin channel**: `<tenant>.admin.flexsource.internal` and the console, HTTPS only | Operators only, from allowed machines |

estavo-hooks' internal API (used by the sites) is on the private Docker network only.

## Ingress: Cloudflare → NPM → Tailscale → billing-main
_Status: **Live**_

A client's public name (or `hooks.flexsourceltd.com`) points at **Cloudflare** (proxied DNS); Cloudflare forwards to **NPM** (Nginx Proxy Manager, on the `webcontrol` VPS), which ends HTTPS with the wildcard certificate and has one proxy host per client domain; NPM reaches billing-main over **Tailscale** through the subnet router 10.100.56.1. billing-main sees NPM as 100.67.133.46. The exact values for a new client are in section 5 of `docs/onboarding-new-client.md`, and the hooks path in `docs/npm-cloudflare-hooks.md`.

## The admin channel
_Status: **Live**_

A second, private door (port 8044) for everything that is Flexsource's rather than the client's: the console, single sign-on into a client's site, Master links, and the accounts that belong to operators. It has no public DNS record, no NPM host, and is open only to machines you allow, using the self-signed wildcard certificate for `*.admin.flexsource.internal` (there is no certificate authority: each operator machine trusts that certificate itself). With `admin-enforce` on, operator accounts and Master links work only here. A1 has the details.

## Diagram
_Status: **Live**_

```
 resident / staff ──▶ Cloudflare ──▶ NPM (webcontrol) ──Tailscale──▶ 10.100.56.12:8042 ─▶ frontend ─▶ tenant site ─┐
                                                                                                                    ├─▶ database
 Paystack ──▶ Cloudflare ──▶ NPM ──Tailscale──▶ 10.100.56.12:8043 ─▶ estavo-hooks ──(signed events)──▶ tenant site ─┘      (and the ledger)
 operator ───────────(hosts file, LAN or Tailscale)──────▶ 10.100.56.12:8044 ─▶ admin frontend ─▶ console (own container) ─Open (SSO)─▶ tenant site
                                                                                        └─▶ ops runner on the host (key and socket only in the console's container)
```

## Glossary
_Status: **Live**_

| Term | Meaning |
|---|---|
| Tenant / client | One estate or landlord with its own site |
| Registry | `ops/tenants/<id>.yaml`: the one description of a tenant |
| Master | Flexsource's all-powerful operator role on a site (never given to a client) |
| Operator | A Flexsource person with a console login (role *Flexsource Operations Master*) |
| Console | The operators' site; sign-in and **Open** |
| Estate President / Administrator | The client's governing and operating roles (B1) |
| Licence | The signed document that says what a client may use and until when (A3) |
| Plan | Flow (monthly, from the credit), Annual (a prepaid term), Own (one-off fee plus yearly maintenance) |
| Licence credit | The client's prepaid balance with Flexsource (internal name: wallet) (A5) |
| Sweep | Flexsource's small capped share of an online payment that refills the credit |
| Entitlement | A feature or service the client may use, granted by a signed list per client (A4) |
| The pause (hold) | One thing with two causes (a lapsed licence, or an empty credit): the estate's **staff tools pause**, and nothing a resident does. Residents sign in, pay and get receipts, visitor codes and the gate carry on, and resident notices still go (A3) |
| Grace | The warning period before the pause (A3) |
| Subaccount | The client's own Paystack account that its residents' payments settle to |
| Hooks | The estavo-hooks service |
| `FLX-` / `RCT-` | Tax Invoice numbers / receipts for licence credit |
