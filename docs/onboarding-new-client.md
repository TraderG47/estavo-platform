# Onboarding a new client (estate or rental), step by step

Written 25 Dec 2026 and run end to end once on a throwaway tenant (`test-estate`, section 12). **[you]** is a dashboard click or a
decision only Gabriel can make; **[cmd]** is a command run on billing-main from `~/estavo` (the console v2 "New client" flow will
drive the same commands). Nothing here prints a secret; the few things that do (links, codes) say so.

Rules that apply throughout: a **real customer** is licensed only on Gabriel's explicit word naming the tenant, plan and period; its
payments stay on **test** until Gabriel names the live switch; the client's legal documents are the client's responsibility.

## 0. Before you start: what you need from the client
Estate name; a short **payment prefix** (3-4 capital letters, unique, locked once paid); the site's domain (for example `greenpark.estate.ng`
or a subdomain of flexsourceltd.com); the plan and prices agreed (Flow, Annual or Own) and the **written approval** of them; the
estate's bank name and account number (for the Paystack subaccount); the names and e-mail addresses of the President and the Finance Office
and of the people who will use the office desk; the unit and resident lists (section 9).

## 1. The registry file  [cmd: edit + commit]
Create `ops/tenants/<id>.yaml` (id = lowercase letters, digits, hyphens). No secrets, ever. Template (a customer, not staging):
```yaml
id: greenpark
display_name: Green Park Estate
short_code: GPK               # payment prefix: 3-4 capitals, unique across tenants
tenant_type: estate           # estate | rental
bench: billing-main
site_name: greenpark.estate.ng      # the primary domain; the site is named after it
extra_domains: []             # more names for the same site (section 5)
status: active
company:
  name: Green Park Estate     # the Company created on the site
payments:
  provider: paystack
  environment: test           # stays test until Gabriel names the live switch
backup:
  r2_prefix: greenpark
billing_approval:             # required before a plan licence is signed (section 3)
  approver: "Mrs A. Bello, Treasurer"
  date: "2026-12-20"
  document: "Signed order form OF-2026-014 (kept in the client folder)"
```
For a throwaway or demo tenant add `staging: true` (it then needs no approval record and gets licensed automatically), plus
`allow_no_subaccount: true` under `payments` while Paystack KYC is pending. Then:
```
python3 ops/registry.py validate          # must say "Registry valid"
git add ops/tenants/<id>.yaml && git commit -m "Tenant <id>" && git push
```

## 2. Create the site  [cmd]
```
ops/provision_tenant.sh <id> --migrate     # 5-10 minutes; safe to run again, it never deletes anything
```
It creates the site with ERPNext and the ESTAVO app, runs the setup wizard (Company, NGN, Africa/Lagos), registers the site's single
sign-on client on the console, regenerates the domain map and smoke-checks the site. Its last lines say what is left.
Then give the site its credential for estavo-hooks (the payments and WhatsApp service):
```
ops/tenant.py hooks-credential <id>        # creates it once; prints nothing secret
```

## 3. The licence and the approval record  [cmd; you decide]
The `billing_approval` block of section 1 is the client's approved terms. Then, **only on your word** naming client, plan and period:
```
ops/license.py issue <id> --plan flow --licensed-units 40 --confirm --requested-by "Gabriel Adeyemo, <date>, <order form>"
ops/license.py issue <id> --plan annual --licensed-units 40 --term term_months=12 --confirm --requested-by "..."
ops/license.py issue <id> --plan perpetual --licensed-units 40 --confirm --requested-by "..."      # Own
ops/license.py show <id>
git add ops/tenants/<id>.yaml && git commit -m "Licence for <id>" && git push
```
Prices come from the built-in defaults and `ops/platform.yaml` `licence_defaults`; set the client's prices as `--term unit_price=...`,
`--term onboarding_fee=...` and so on (`estate_ops/licensing/core.py PLAN_TERMS` lists them). A customer without `billing_approval`
is refused. Annual and Own clients can pay renewals on Paystack and be renewed automatically: set `licence_auto_renew: true` in the
registry file, only when you decide.

## 4. The first accounts  [cmd]
```
ops/tenant.py create-estate-president <id> --email <e-mail> --name "Full Name"
ops/tenant.py create-estate-admin     <id> --email <e-mail> --name "Full Name"    # the Finance Office, the office desk
```
Use real e-mail addresses (a placeholder domain such as `.invalid` is refused; for a test use `example.com` with `--reset-link`, which sends nothing). Each person gets an e-mail (from the estate's own sender name, "<Estate> via ESTAVO") to set a password; this is the welcome message.
**Two-factor sign-in is on from the start** for the Estate President, the Estate Administrator and the Finance Office (provisioning sets `estavo_staff_2fa`; `ops/tenant.py staff-2fa <id> on|off` shows or changes it, and it must be **on** before the estate goes live). Tell each of them, when you send the welcome e-mail: *the first time you sign in, ESTAVO shows a QR code; scan it with an authenticator app on your phone (Google Authenticator, Microsoft Authenticator or similar), then type the 6-digit code from the app each time you sign in. Keep your phone safe: if you lose it, write to support@flexsourceltd.com and Flexsource resets your authenticator.* (The Estate Office is not asked for it; guards sign in with one-time keys.) A second President or Administrator needs `--additional`. For staging, send nothing: add `--reset-link` (prints a one-time link, which
stays on your screen only). Everyone else is added by the estate's own President or Administrator inside the site.

## 5. The domain  [you + cmd]
1. **[you] Cloudflare:** add the DNS record `<site_name>` → the webcontrol VPS (46.62.238.49), **proxied**.
2. **[you] NPM** (webcontrol VPS): a proxy host for `<site_name>` → `http://10.100.56.12:8042`, the certificate (the wildcard if the name is under flexsourceltd.com, otherwise a new Let's Encrypt certificate for the name), Force SSL, WebSockets on.
3. **[cmd] Add the name to ESTAVO** (only for a name other than `site_name`): put it under `extra_domains:` in the registry file, then
   ```
   python3 ops/registry.py validate && ops/stack.sh reload-map
   ```
4. **[cmd] The admin name** `<id>.admin.flexsource.internal`: after provisioning, run `ops/stack.sh admin-hosts` and **add the new line to the
   operator's hosts file** (`/etc/hosts`) on each admin machine. A resolver line would cover every client, but the hosts file is the setup in use.
5. Check: `curl -s https://<site_name>/api/method/ping` answers `{"message":"pong"}`; open `https://<id>.admin.flexsource.internal:8044/api/method/ping` from an admin machine.

## 6. Paystack subaccount  [you + cmd]
The estate's bank account is verified by the bank first; nothing is created until you confirm the name:
```
ops/tenant.py paystack-subaccount create <id> --business-name "Green Park Estate" --bank-code 044 --account-number 0123456789
ops/tenant.py paystack-subaccount create <id> --business-name "Green Park Estate" --bank-code 044 --account-number 0123456789 --confirm-name "<the name the bank returned>"
ops/tenant.py paystack-subaccount status <id>
```
**[you]** While Paystack KYC is pending the create call answers 403: create the subaccount on the Paystack dashboard and record it with
`ops/tenant.py paystack-subaccount set <id> --code ACCT_xxxx --reason "created on the dashboard"`. Live payments need the subaccount
verified on Flexsource's dashboard (`--verified`) and your naming the live switch (`paystack-environment <id> live --confirm --requested-by "..."`).

## 7. The onboarding prepayment and the licence credit  [cmd]
A Flow client's one-off onboarding fee and first credit are recorded when the money arrives (a bank transfer you have seen):
```
ops/tenant.py wallet-credit <id> --category onboarding_prepayment --amount 150000 --reason "Transfer <reference>" --reference <bank reference>
ops/tenant.py wallet <id>                  # balance, activation, entries
```
The licence activates when the credit reaches the prepayment target. Later top-ups are paid by the client on `/subscription-credit`.

## 8. Staff and roles  [the client does this]
The President and Administrator add the rest of the staff in the site (Users → role). `docs/roles.md` lists the roles.
Guards use the gate page (`/gate`); residents sign in from their WhatsApp number or e-mail through the portal.

## 9. Data import: units and residents  [cmd/you]
Use Frappe's Data Import with the templates in `docs/templates/` (order and column rules: `docs/bulk-onboarding.md`):
Block → Customer → Building → Contact → Unit → Unit Occupant. Send the client the CSV templates; check their files before loading.
```
ops/stack.sh exec -T backend bench --site <site_name> data-import --file <file.csv> --doctype Building --type Insert --mute-emails
```
(Desk → Data Import does the same and shows errors per row.)

## 10. Email and sender names  [automatic]
Every site sends through the platform mailbox with the sender "<Estate name> via ESTAVO" and Reply-To set to the estate's office address
(Estate Settings → office e-mail); with none set, replies go to `support@flexsourceltd.com` and a warning is logged. Set the office
address before the first notice goes out.

## 11. Go-live checklist  [you]
- [ ] Licence issued and `ops/license.py show <id>` says active
- [ ] Domain answers over HTTPS; admin name answers on the admin channel
- [ ] Subaccount recorded and verified; payments environment still **test** until you name the switch
- [ ] Onboarding prepayment recorded; `/subscription-credit` shows the credit
- [ ] President and Finance Office signed in **with their authenticator app** (staff two-factor on); office e-mail set
- [ ] Units and residents imported and spot-checked
- [ ] Nightly backup includes the site (`ops/backup.py list <id>` after 01:30) and the restore drill has passed on this platform
- [ ] A test payment on the estate's own checkout completes and shows in the books

## 12. Dry run (25 Dec 2026)
Run on `test-estate` (a staging tenant, registry file as in section 1 with `staging: true`), using only this document, on 25 Dec 2026. Every step worked **after fixing these gaps** (all fixed on main in the same change):

| Step | What went wrong | Fix |
|---|---|---|
| 2 provision | The setup wizard failed: `Global Defaults: default_currency`. Frappe v16 marks its own wizard complete when a site is created, so ERPNext's stages take country, time zone and currency from System Settings, not from what is passed | `ops/provision/setup_tenant.py` sets System Settings first |
| 3 licence | `ops/license.py issue --plan flow` failed installing the licence: `bench set-config --parse` reads a Python literal, and a plan licence carries `null` values (JSON `null` is not one). It would have hit every real client's first plan licence | `licence_literal()` writes a Python literal; tested |
| 4 accounts | `--email president@test-estate.invalid` is refused (placeholder domains are not real addresses). The error shows as a confusing `name 'estate_ops' is not defined` from `bench execute` | Use a real domain (`example.com` for a test); noted in section 4 |
| 7 credit | `ops/tenant.py wallet`, `wallet-credit` and `wallet-debit` did not exist (the runbook used them) | Added; they work once hooks is redeployed (they pass `--by` to the new hooks CLI) |
| 9 import | `docs/templates/unit_template.csv` used the Unit Type `Duplicate`, which is not allowed (Standalone, Terrace unit, Flat, Plot) | Template corrected |

What was checked and passed: registry validation; provisioning (about 25 minutes the first time; the wizard stage is the slow part); `hooks-credential`; the licence shown active; president created with a one-time link (not displayed); the site answers `{"message":"pong"}` through the public frontend with the `Host` header and on the admin channel at `test-estate.admin.flexsource.internal:8044`; the client appeared on `/console` with an Open link automatically; Block, Customer, Building and Unit imports (2, 4, 6 and 9 records). Not exercised, because they need a real client or a person: Cloudflare and NPM (step 5.1 and 5.2), a real bank account for the Paystack subaccount (step 6; staging has `allow_no_subaccount`), the live domain's certificate.

