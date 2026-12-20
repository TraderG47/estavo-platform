# Single sign-on for Flexsource operators (spec 4.4)

Operators sign in **once, on the console**, with a password and a 2FA code, and are then let into any tenant site as that site's Master
user. Nothing here is reachable except on the admin channel (`docs/admin-channel.md`). Estate users and Frappe's own login are unchanged.

## Set-up (once)
1. The admin channel is live (`docs/admin-channel.md`, steps 1-6).
2. `ops/console.py create` makes the console site `master.admin.flexsource.internal` (a full Frappe site; a few minutes), registers every
   tenant's sign-in client and turns the sign-in on for each tenant. New tenants are registered by `ops/provision_tenant.sh`.
3. `ops/stack.sh admin-enforce on` (after a good look at the admin names), as in the admin channel guide.

## Adding an operator
Run these **in your own shell** (two of them print a credential):
```
ops/console.py operator-add someone@flexsourceltd.com --name "Full Name"     # no password, no e-mail
ops/console.py operator-2fa someone@flexsourceltd.com                        # prints the authenticator-app setup URI (a secret)
ops/console.py operator-reset-link someone@flexsourceltd.com                 # prints a one-time link to set a password (a credential)
```
Scan the URI with an authenticator app; open the reset link at `https://master.admin.flexsource.internal:8044/...` (replace the host the link
names with the console's admin name if needed) and set a password. The console has no outgoing e-mail, so nothing is e-mailed.

## Signing in to a tenant
Open `https://<tenant-id>.admin.flexsource.internal:8044/api/method/estate_ops.sso.login` (for example `demo-estate`). You are sent to the
console (password and code if you are not signed in there), then straight back to the tenant's desk as its Master user. Every entry in the
tenant's Master Action Log for that session names you. A session lasts at most **8 hours**.

## Taking access away
```
ops/console.py revoke someone@flexsourceltd.com --reason "..."           # ends their open sessions on every tenant; they can sign in again
ops/console.py operator-remove someone@flexsourceltd.com --reason "..."  # disables the account AND ends their sessions everywhere
```
Removal is central: with the role gone the console issues no token, so no tenant lets them in. Nothing is copied to the tenants.

## Break-glass
The signed Master link (`ops/master.py open ...`) still works, on the admin channel only, for when the console is down. Every use is logged on
the tenant ("Break-glass: Master link used", with the link's reason) and, if `estavo_alert_email` is set in the common site config, e-mailed.

## What it checks
Authorisation code flow with PKCE (S256); a `state` bound to the browser by a cookie and spent once; a nonce; the ID token's signature
(HS256, the client's secret), audience, issuer (the console's internal address, which Frappe puts in `iss`), expiry and nonce; and the
operator role in the token. Any failure is a plain 404 on the tenant, with the reason in `sites/<site>/logs/estavo_sso.log`.
Each client's secret is a file `secrets/sites/<site>.sso-secret` (mode 600), never printed.
