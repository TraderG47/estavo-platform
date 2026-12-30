# A1 · Access

Applies to: main, 31 Dec 2026  ·  Status: DRAFT for review (batch 4)

Everything an operator does to a client goes through the **admin channel**: a private frontend on `10.100.56.12:8044`, never through NPM or Cloudflare. Estate staff and residents are unaffected.

## Admin channel: names and certificate
_Status: **Live**_

**When to do this:** a new admin machine, or the certificate nears expiry. **Who:** Gabriel.

1. Names: the actual setup is the **hosts file** on each admin machine (`/etc/hosts`). Run `ops/stack.sh admin-hosts` on billing-main and put the lines it prints in the machine's hosts file: one line per client plus the console. **Every new client adds a line**, so repeat this after provisioning (A2). A resolver line (`address=/admin.flexsource.internal/10.100.56.12`) would cover every client at once, but it is optional and not what is in use.
   **Working away from the LAN:** the admin address is on the LAN. With `admin-enforce` on, admin work (the console, **Open**, Master links) from outside the LAN needs Tailscale into it first; the hosts-file lines then work as they do on the LAN.
2. Certificate: one self-signed wildcard for `*.admin.flexsource.internal`, expires **25 Jan 2028**, SHA-256 fingerprint `C4:74:6A:FF:…:1D:17`. There is no CA, so the browser warns on first visit.
3. Before accepting the warning, compare the fingerprint the browser shows (certificate details, SHA-256) with `ops/admin_cert.py check` on billing-main. Equal: accept. Different: stop, someone may be in the middle.
4. Renewal (before the expiry; the daily check e-mails alerts@ 30 days before): follow *Renewing it* in `docs/admin-channel.md`. You run it yourself on billing-main, because the key stays there.

**What you should see:** `https://master.admin.flexsource.internal:8044/` loads the console sign-in. **If it goes wrong:** a 502 right after a deploy means the admin frontend still points at the old backend: `ops/stack.sh reload-map` (it reloads nginx), then `ops/check_stack.sh`.

![ ](img/A-1-1.png) _Browser certificate details showing the SHA-256 fingerprint._

## `admin-up` and `admin-enforce`
_Status: **Live**; **admin-enforce has been ON since 26 Dec** (verified: console and 2FA on 8044, **Open** into both staging clients, the Master account refused on the public site, estate staff still signing in on the public path)_

```
ops/stack.sh admin-up                start the admin frontend (needs the certificate and ESTAVO_ADMIN_BIND)
ops/stack.sh admin-enforce on|off    on: admin-only accounts and Master links work only on the admin channel
```
`on` first checks that the admin frontend answers for every active tenant and refuses otherwise. `off` undoes it at once. With enforcement on, an admin account that signs in on the public path gets the same answer as an unknown user. **If it goes wrong:** `ops/stack.sh admin-enforce off` undoes it at once. Turning it on or off restarts the frontends and **ends open sessions**, so sign in again afterwards.

## Operator sign-in, 2FA and the console
_Status: sign-in **Live**; the console's read-only screens (v1): **Live** (deployed 26 Dec); actions (v2): **Coming**_

An operator is an account on the console site with the role *Flexsource Operations Master*; two-factor (authenticator app) is required for the role.

**Add an operator** (Gabriel):
1. `ops/console.py operator-add <email> --name "Full Name"` creates the account with no password.
2. In **your own SSH session** (these print a credential): `ops/console.py operator-reset-link <email>` gives the person a one-time link to set a password, and `ops/console.py operator-2fa <email>` prints the authenticator setup URI. Give each to the person over a private channel; never paste them into chat.
3. The person signs in at `https://master.admin.flexsource.internal:8044/` with the password and the 6-digit code, and lands on `/console`: every client with its environment, licence status, plan, prepaid credit, target balance and open alerts, and an **Open** button.

**Remove an operator:** `ops/console.py operator-remove <email> --reason "…"` disables the account and ends their sessions on every client site. `ops/console.py revoke <email> --reason "…"` ends the sessions only.

**Lost 2FA device:** the person installs the authenticator again from the same secret: run `ops/console.py operator-2fa <email>` in your own shell. If the device or the URI may have been stolen, remove the operator and add them again (a new secret).

**The screens (v1, read-only):** `/console` (clients), `/console/client?id=<client>` (licence fields, the credit and its latest entries, statements, renewal invoices and receipts as PDF downloads, alerts) and `/console/platform` (VAT settings and their history, the platform's books for the month, every open alert). The figures come from the platform ledger through the console's own credential, which only reads: `ops/console.py hooks-credential` installs it (provisioning does it for a new console; `--rotate` changes it; it is never printed). If the ledger cannot be reached the page says so and the client list still shows. Nothing on these screens changes anything. The WhatsApp rate table, backups/health and the Master Action Log across clients are **Coming** (3w-2 and console v2).

`ops/console.py status` shows the console site and its address. `ops/console.py create` and `register-client` are for building the console and adding a client's sign-in; provisioning runs them.

![ ](img/A-1-2.png) _The /console landing with a client row and its Open button._

## Console actions and the ops runner
_Status: **Built** (slice 1, 27 Dec; goes live when the runner is started). More actions follow: licence issue and renew, payment settings, WhatsApp numbers, modules, New client_

**Console > Actions** (`/console/actions`, operators only) does a few things you otherwise do with `ops/` commands: show or change a **platform setting** (VAT, bank details, the WhatsApp dollar rates, `usd_ngn_rate`), **back up now**, see a client's **WhatsApp usage** for a month, **acknowledge a payment alert**, and **reset a staff member's two-factor** (only after the identity checks in A11). Every action is asked twice: you fill in the form, the console **shows exactly what it will do**, and only **Confirm and run** (good for five minutes, for those arguments, for you) runs it. A backup runs in the background and the page follows it.

**How it is built, so you can trust it.** The console holds no keys and no Docker socket. It asks the **ops runner**, a small process on the host that runs as the ops user and listens on a private Unix socket (`~/estavo-stack/run/runner.sock`, mode 600, mounted into the **console's own container** `backend-console` and nowhere else). The runner takes **only a list of named actions** with typed arguments, never a shell or free text beyond the fields each action names, and runs the matching `ops/` command, which opens its own keys as always. Each request is **signed** with a key (`~/estavo-stack/secrets/runner/runner.key`, mode 600, never printed) that is mounted, read-only, in that same container only, so a client's site (which runs in the shared backend) can neither read the key nor reach the socket. A request is valid for 60 seconds and must also **name the console site and carry the operator and a digest of their session**; the runner refuses anything else, and a confirmation is good only in the session that asked for the preview. **Resetting a person's two-factor also asks for your own current 6-digit code** (checked on the console against your authenticator; five wrong tries lock it for 15 minutes, and a code works once), so a stolen session alone cannot do it. Every request, refused, previewed or run, is appended to `~/estavo-stack/master-actions.jsonl` (who, what, the arguments with sensitive values masked, the result), and a confirmed action also goes to the console site's Master Action Log.

**Start it once** (and after a reboot): `ops/runner.py init-key` (first time only), then `ops/runner.py serve` in the background; the cron watchdog starts it if it is not answering. `ops/runner.py status` says whether it answers; `ops/runner.py call <action> --args '{...}' --operator <your e-mail>` does the same from the shell (the preview first). If the page says the runner is not answering, start it; the `ops/` commands still work as before.

## SSO: "Open" into a client
_Status: **Live**_

On `/console`, **Open** next to a client starts the ordinary single sign-on to that client's site on the admin channel: you arrive signed in as an operator, with no password for the client. It works only for the operator role; the session lasts 8 hours and can be ended with `revoke`. Every operator session is recorded against the operator's name in the client's Master Action Log.

## Break-glass: Master links
_Status: **Live**_

**When to use:** only when single sign-on is unavailable (the console is down). **Who:** Gabriel, on billing-main, in his own shell: the link is a credential and is never pasted anywhere.
```
ops/master.py open <tenant> --reason "…" [--as <user>] [--lan | --admin]
ops/master.py link --all --reason "…" [--lan | --admin]
```
A link is one-time, valid 60 seconds, signed with the Master key and good for one client's site only. Using it opens that client's desk as its Master user (or as `--as`). **The alert it raises:** Frappe shows an in-app alert and sends a "Security Alert" e-mail to the impersonated user with your reason, and the use is logged in `~/estavo-stack/master-actions.jsonl` and in the site's Master Action Log. Once `admin-enforce` is on, links always point at `https://<tenant-id>.admin.flexsource.internal:<port>`.

**Master links are for people only.** Every use mails the alert, and nothing suppresses it by reason text or by source address. The automated checks (`ops/check_stack.sh`, `ops/clickthrough.sh`) therefore never use one: they sign in as the tenant's **check account**, `estavo-check@estavo.example`, a System Manager user that exists **only on staging tenants** (an admin-only account: refused on the public path, accepted on the admin channel). It is created at migrate on a staging site, never created on any other site and disabled if it is found there. Set it up once per staging tenant: `ops/tenant.py check-account <tenant>` (refused for a customer tenant; `--rotate` makes a new password). The password is made on the host, kept in `~/estavo-stack/secrets/checks/<site>.check` (mode 600, a folder the shared backend does not mount) and given to the site on standard input; it is never printed. A check never opens a customer tenant's desk: `check_stack` reads such a tenant through `bench`, read-only. If a "Master link used" mail ever arrives with the reason `check_stack.sh` or `clickthrough.sh`, something has gone back to using a link: treat it as a fault to fix, not as noise.

## The console's Actions screen
_Status: **Live**_

**When to do this:** any change to a client that you would otherwise type on billing-main. **Who:** Gabriel (Master).

Open the console (`https://master.admin.flexsource.internal:8044/`), then **Actions**. Pick an action, fill its form and choose **Preview**: the screen shows the exact command and a confirmation token, valid for five minutes in this session only. **Confirm** runs it. Every request, whether refused or run, is appended to `master-actions.jsonl` (sensitive values masked); that file is the audit trail and is never edited or emptied.

The actions: platform settings (show, change), back up now, WhatsApp usage, acknowledge a payment alert, reset a staff member's two-factor (asks for your own current code), **licence** (show, issue, renew), **payments** (test or live), **WhatsApp number** (assign, release, move), **entitlements** (show, grant, revoke), and **New client**. Each runs the same `ops/` command you could run by hand, so that command's own rules still apply.

**The words.** For a real client (not a staging one) the screen asks you to type, in a field, the exact words naming the client and what you are doing, shown in the form's help: `<client> <kind> <period>` for a licence, `<client> renew <years>`, `<client> grant` or `revoke`. A client's licence is signed only when you name the client, the kind and the period. Going live on Paystack needs `LIVE <client>`.

**If it goes wrong:** a refusal names the rule it broke (a price term missing or zero, no billing approval on record, a number another client still holds). Nothing is changed by a refused request. The runner is kept up by a cron watchdog; `ops/runner.py status` tells you whether it answers.
