# Go-live runbook for one client (licence to the first invoice run)

Status: v1, 31 Dec 2026. **Rehearsed once on a throwaway client** (`golive-test`, a staging tenant) on 30 to 31 Dec 2026, including a backup and a restore drill; what the rehearsal found is in section 12 and is already fixed. It covers one client, in order, from "the order form is signed" to "the first monthly invoice run has gone out and a backup of it has been restored once". `docs/onboarding-new-client.md` is the longer reference for each step; this is the order to follow and what to check at each point.

**Who:** Gabriel (Master). **Where:** billing-main, from `~/estavo-main` (always on main), or the console's *Actions* for the steps that have one. A **[you]** step is a decision or a dashboard click. Nothing here prints a secret; the few things that print a link or a code say so.

## 0. Gates: do not start until all are true

| Gate | Check |
|---|---|
| The client's **approved terms are in writing** (plan, prices, units, period) and you have named the client, the plan and the period | the signed order form; its reference goes in the registry's `billing_approval` |
| Free disk is above 15% | `df -h /` |
| The three copies of the backup key exist (a quarterly check; the private key is never on billing-main) | Mac, VirtualBox host, Apple Passwords |
| The last deploy is green | `ops/check_stack.sh` says ALL CHECKS PASSED |
| **Live Paystack is NOT part of this runbook.** Live needs the Paystack KYC to clear and then your word naming the client. Until then the client stays on **test** | `ops/tenant.py paystack-environment <id> test` shows test |
| WhatsApp templates (Q12) are not approved: the client's messages are **e-mail only** | nothing to do, but tell the client |
| For a rental business: the **rent fee terms** (percentage, per-unit minimum) are decided; a rental licence is refused without them | `ops/license.py issue` refuses an unset price term |

**Rollback of the whole thing before step 5:** nothing is live; remove the registry file (never committed) and, with your OK, drop the site (step 2's rollback). After step 5 the client is on real data: use the restore points named below.

## 1. The registry file (the client exists in the books)  [console New client, or `ops/tenant.py new-client`]
```
ops/tenant.py new-client <id> --name "<Company>" --code <ABC> --type estate|rental --site <host> --requested-by "Gabriel, <date>"
```
(or Console > Actions > **New client**). It writes `ops/tenants/<id>.yaml` as a **real client**: active, Paystack **test**, no WhatsApp number, no licence. Then add the `billing_approval` block by hand (approver, date, document) and commit.
**Check:** `python3 ops/registry.py validate` says "Registry valid"; `git status` shows the new file. **Rollback:** delete the uncommitted file.

## 2. The site
```
ops/provision_tenant.sh <id> --migrate        # 20 to 30 minutes on this host; safe to run again, deletes nothing
ops/tenant.py hooks-credential <id>           # the site's credential for estavo-hooks (prints nothing secret)
```
It makes the site with ERPNext and the ESTAVO app, the Company, the estate settings from the registry, the admin password (a file, never shown), the single sign-on client, the domain map, and a smoke check. A **staging** tenant is also licensed (a 3-month demo), entitled and given made-up demo data; a **real client is not**.
**Check:** `curl -s -H "Host: <site>" http://10.100.56.12:<port>/api/method/ping` answers pong (the provisioning prints the check); `ops/stack.sh admin-hosts` lists the admin name. **Rollback (needs your OK, it deletes a site):** only for a site that never held data: `ops/stack.sh exec -T backend bash -c 'bench drop-site <site> --no-backup --force --db-root-username root --db-root-password "$(cat /run/secrets/db_root_password)"'` after taking its backup (the password is read inside the container and never shown; it takes about 5 minutes), then remove the registry file and `ops/stack.sh reload-map`. Backups of the site and its licence copies are never deleted.

## 3. The licence  [you name it; console Licence: issue, or `ops/license.py issue`]
Only on your word naming client, plan and period. Every price term must be given and above zero (a rent fee minimum may be an explicit 0).
```
ops/license.py issue <id> --plan flow --licensed-units 40 --term unit_price=500 --term onboarding_fee=150000 --confirm --requested-by "Gabriel, <date>, <order form>"
ops/license.py show <id>
git add ops/tenants/<id>.yaml && git commit -m "Licence for <id>" && git push
```
**Check:** `show` says `active`, the plan and the units. **Rollback:** a licence cannot be un-signed; issue the corrected one (the latest governs; every one stays in the log).

## 4. Entitlements, accounts and two-factor
```
ops/features.py grant <id> <key>... --confirm --requested-by "Gabriel, <date>"     # only what the plan includes; ops/features.py list
ops/tenant.py create-estate-president <id> --email <real address> --name "<Full Name>"
ops/tenant.py create-estate-admin     <id> --email <real address> --name "<Full Name>"     # the Finance Office, the office desk
ops/tenant.py staff-2fa <id> on
```
**Check:** `ops/features.py show <id>` matches the plan; each person got the e-mail to set a password and signs in **with their authenticator**. **Rollback:** `features.py revoke` (data is kept); a wrong account is disabled in the site by the President.

## 5. Settings: everything that sends stays OFF
In the site, Estate Settings: the **office e-mail** (replies go there), the payment prefix is already set, VAT and the charge amounts per unit type, and the services the client uses. **Leave "Automatic notifications" OFF and "Monthly billing" OFF** until step 8. A rental client: the rent settings (frequencies offered, late fees off, quit notice periods, reminder days).
**Check:** `ops/check_stack.sh`; Estate Settings shows `notifications_enabled` 0 and `billing_enabled` 0. **Rollback:** every setting is changed back in the same form (changes to levies and charges wait for the President).

## 5a. A practice site, before the staff are trained  [cmd; takes about half an hour]
Staff learn on a copy that cannot hurt anyone, never on the client's own site. From the client's registry file:
```
ops/tenant.py training-site <id>            # makes <id>-training: staging, made-up residents, Paystack test, no WhatsApp number, notifications off, e-mail muted
```
Commit `ops/tenants/<id>-training.yaml` (check_stack warns until it is committed), then do for it what step 6 does for any site (Cloudflare and NPM for its site name, `<id>-training.<client's domain>`). Add each trainer as a staff user with their own e-mail (`create-estate-admin`, or `--reset-link`), with the roles they will have for real. It has the client's services except the internet link. **Check:** sign in as a trainer and walk the Quick-Start Card for their role (`ESTAVO-Quick-Start-Cards.pdf`); the command's own check reports that no contact could be reached (`ok: true`).

Every night at 03:40 the site is put back to its reference copy (`ops/tenant.py training-reset --all`), so anything the trainers did is gone by morning: tell them so. To reset it by hand, `ops/tenant.py training-reset <id>-training`. **When training is over:** `ops/tenant.py training-remove <id>-training --confirm <its full site name>` drops the site (the client's own site is never touched), then commit the deletion of its registry file.

## 6. The domain, the subaccount and the credit  [you + cmd]
1. **[you]** Cloudflare: `<site>` proxied to the webcontrol VPS. **[you]** NPM: proxy host to `http://10.100.56.12:8042`, Force SSL, WebSockets. Then `ops/stack.sh admin-hosts` and add the new line to each admin machine's hosts file. **Check:** `https://<site>/api/method/ping` and `https://<id>.admin.flexsource.internal:8044/api/method/ping`.
2. Paystack **test** subaccount: `ops/tenant.py paystack-subaccount create <id> ...` (see `docs/onboarding-new-client.md` section 6; while the KYC is pending record the dashboard-made one with `set`). **Check:** `paystack-subaccount status <id>`; the environment is still **test**.
3. The onboarding prepayment, when the money has arrived: `ops/tenant.py wallet-credit <id> --category onboarding_prepayment --amount ... --reference <bank reference>`. **Check:** `ops/tenant.py wallet <id>`; `/subscription-credit` shows the credit.

## 7. The data: units and residents  [take a restore point first]
```
ops/backup.py run <id> --label pre-import --no-upload
```
Then load in order (Block, Customer, Building, Contact, Unit, Unit Occupant) with the templates in `docs/templates/` (`docs/bulk-onboarding.md`). **Check:** counts equal the client's own list (units, residents); open five units at random; the **fiscal year** for this year **and next** exists (`ops/stack.sh exec -T backend bench --site <site> execute frappe.get_all --kwargs '{"doctype":"Fiscal Year"}'`; the site now keeps them itself, but check). **Rollback:** the restore drill below on the `pre-import` backup (scenario A, in place) puts the site back as it was.

## 8. The first invoice run
Before it: a **second restore point**, `ops/backup.py run <id> --label pre-first-run --no-upload`. Switch **Monthly billing** on for this client (Estate Settings), leaving notifications off. Run the month:
```
ops/stack.sh exec -T backend bench --site <site> execute estate_ops.billing.monthly.generate_monthly_invoices --kwargs '{"company":"<Company>","month":"<YYYY-MM-01>"}'
```
**Check:** the answer is `{"created": N, "existing": 0, "exceptions": [...]}`: N is what you expect (every occupied unit), each exception is understood (a vacant unit "not billed" is fine; an "error (see Error Log)" is not). Run it **a second time**: it must say `created: 0` and `existing: N`. Open three invoices and compare with the charge amounts. **No message has gone out:** automatic notifications are still off, so every invoice e-mail and reminder is held (rental clients too). **Rollback:** do not cancel invoices one by one; restore `pre-first-run` (scenario A) and start step 8 again.

## 9. Messages on
When you are satisfied, **Flexsource switches "Automatic notifications" on** for the client (Estate Settings, or the Master). From then the invoices' notices, reminders and (for rentals) the daily reminders go. **The first time** it is switched on, each household also gets **one "your current balance" message** (e-mail, with the Pay link; WhatsApp when a template is approved) instead of the invoice e-mails that were held while it was off: it is sent once ever for a household, however often the switch is flipped. Warn the office that this goes out to every household at once. **Check:** the Message dry run report is clean; the first real notice reaches an address you control; the Notification Log shows one `current_balance` row per household. **Rollback:** switch it off: held messages are not lost, they go when it is on again.

## 10. Backups and one restore drill for this client  [do this before the client's first payday]
```
ops/backup.py run <id>                      # encrypted, with the off-site copy; ops/backup.py list <id> shows it after the 01:30 run too
```
The restore drill (the private key is **never** on billing-main; decrypt on your Mac, stream the plain tar to `~/estavo-restore/`, as in `docs/runbook-data-recovery.md`):
```
ops/backup.py restore-scratch <id> ~/estavo-restore/<id>-restore.tar     # a throwaway site beside the live one; it can send nothing
ops/backup.py scratch-get <id> "Sales Invoice" --limit 5                  # read from it
ops/backup.py drop-scratch <id>                                           # remove only the scratch site
shred -u ~/estavo-restore/<id>-restore.tar                                # the plain copy
```
**Check:** the scratch site's counts equal the live site's (`restore-scratch` prints them). **Rollback of a real restore (scenario A):** `ops/tenant.py maintenance <id> on`, `ops/backup.py restore <id> <tar> --confirm-site <site>` (it takes its own `pre-restore` copy first, kept), `ops/tenant.py paystack-reconcile <id> --since <restore point>`, `ops/tenant.py maintenance <id> off`.

## 11. Hand-over: the checklist you sign
- [ ] Licence active (`license.py show`), committed; billing approval on record
- [ ] President and Finance Office signed in with their authenticator; office e-mail set
- [ ] Domain answers; admin name answers; payments environment is **test**
- [ ] Units and residents match the client's lists; fiscal year this and next exist
- [ ] First invoice run correct and idempotent; messages switched on and one received
- [ ] A backup exists off-site and one restore drill passed for this client
- [ ] The client has been told: e-mail only (no WhatsApp yet), test payments only (live waits for Paystack's KYC and your word)
## 12. What the rehearsal found (30 to 31 Dec 2026, on `golive-test`)
Run from `~/estavo-main` with only this document and the commands in it. The throwaway client was a staging tenant (so the provisioning licensed and filled it by itself, which a real client is not), then dropped at the end with its backup kept.

| Step | Result | Found, and fixed in this change |
|---|---|---|
| 1 New client | worked through the function; **the command line crashed** (`'Namespace' has no attribute 'tenant'`: the new-client branch sat after the tenant lookup) | fixed: the branch comes first; a test runs the real command line |
| 2 Site | **about 25 minutes**, not 5 to 10; made the site, the admin password file, the demo data (staging only), and passed its smoke check | the document now says 20 to 30 minutes |
| 3 Licence | a staging tenant already had a 3-month demo; a plan licence issued with `--confirm` replaced it and `show` said `flow` | none |
| 7 Data | the staging provisioning had made 20 units, 36 customers and 40 invoices for the current month | none |
| 8 First invoice run | **failed for every unit: no Fiscal Year for 2027** (a new site has only this year's), and the Error Log held only the unit's name | fixed: `estate_ops.utils.fiscal.ensure` makes this and next year after every migrate and daily; the billing log now keeps the traceback. After making the year: run 1 `created 40`, run 2 `created 0, existing 40`; the invoice count went 40 to 80 and no e-mail was queued (notifications off) |
| 10 Backup | `ops/backup.py run golive-test --no-upload`: 1.2 MB in 30 s, with its `.sha256` | none |
| 10 Restore drill | a plain tar made on the server (the private key is not here, so a real drill decrypts on the Mac), `restore-scratch` took **57 minutes** for a 1.2 MB backup (creating the scratch site dominates), counts were equal (Unit 20, Customer 36, Sales Invoice 80, GL Entry 160), `scratch-get` read an invoice, `drop-scratch` removed only the scratch site, the plain tar was shredded | plan an hour for the drill and do not run it while deploying (a deploy restarts the backend and would end it) |
| Rollback | `bench drop-site` of the throwaway took about 5 minutes; the registry file is left uncommitted and the backup and licence copies are kept | step 2's rollback command is now complete |
| Tests | on the 31st, 15 billing tests failed (the shared test household "arrived 30 days ago", which is the same month on the 31st) | fixed in the fixture; see `docs/known-pitfalls.md` |
