# A10 · Releases

Applies to: main, 31 Dec 2026  ·  Status: DRAFT for review (batch 4)

## Branches, CI, merge rules
_Status: **Live**_

- Work happens on `feature/*` branches of the repository `TraderG47/estavo-platform` (`~/estavo`). **Never** commit to `main` directly, force-push it or rewrite its history.
- **CI** runs from a request branch `ci/<name>` pointing at the feature head (the run takes about 20 to 25 minutes): the whole site test suite, the hooks tests, the ops tests (`python -m unittest discover -s ops/tests`) and the JSON-stamp check. **Nothing is merged with a failing test.**
- When everything is green, merge with `git merge --no-ff` into `main`, tag it `phase-<n>-<date>` (for example `phase-settings-gates-2026-12-25`), and push `main` and the tag. Merge the **real feature head** the CI ran, not the CI request commit.
- Decisions made while building are logged in `docs/spec-multitenancy.md` section 13; questions for you are batched in `QUESTIONS.md`.

## Deploying, migrations, the stack check
_Status: **Live**_

From `~/estavo` (a worktree on `main`) after the merge, in order:
```
ops/build_image.sh main                    # builds estavo-platform:main (takes several minutes; the host is under IO load meanwhile)
ops/stack.sh sync                          # config and secrets files in place
ops/stack.sh up -d                         # new containers on the new image
ops/stack.sh admin-up                       # recreate the admin frontend: `up -d` skips it (it is a profile), and it renders its nginx template only when it starts
ops/migrate_all.sh                         # each active tenant in turn: maintenance on, backup, migrate, smoke check, maintenance off; stops at the first failure
ops/stack.sh exec -T backend bench --site <console site> migrate     # the console site is not a tenant: migrate it by hand
ops/stack.sh reload-map                    # the admin and public frontends re-read their maps
ops/stack.sh exec -T backend bench --site demo-estate.flexsourceltd.com execute estate_ops.demo_seed.seed_service_records   # one record of each service doctype on the demo estate (idempotent)
ops/clickthrough.sh demo-estate.flexsourceltd.com            # a real browser opens a record FORM of every service; exits 1 if any is refused or missing
ops/check_stack.sh                         # must end ALL CHECKS PASSED (it reads that clickthrough report; it and the clickthrough sign in as the staging tenant's check account, never with a Master link)
git -C ~/estavo-cron fetch -q origin && git -C ~/estavo-cron checkout -q --detach origin/main     # the cron jobs run from this checkout
python3 tools/build_manual_pdf.py          # rebuild the manual PDFs into ~/estavo-stack/manual/ (see below)
```
**A new staging tenant needs its check account once** (`ops/tenant.py check-account <tenant>`, A1) before `check_stack` or the clickthrough can sign in; a customer tenant never has one, and the checks read it only through `bench`. After a deploy, confirm the run sent no break-glass mail: `~/estavo-stack/master-actions.jsonl` has no new line, and the sites' Master Action Logs have no new entry.

**`ops/deploy.sh` does the whole sequence above in one command**, from `~/estavo-main` (it refuses to run unless that checkout is on `main`, clean and equal to `origin/main`): it prints the pitfalls entry count first, then runs each step and **stops at the first one that fails** with `DEPLOY-FAILED: step N (...)` and a non-zero exit. Build, sync, `up -d`, `admin-up`, migrate each site, reload the map, the check accounts, the cron checkout (`~/estavo-cron` must land on the released commit), the demo service records, the clickthrough and `check_stack` are all steps; none is allowed to fail quietly. `ops/deploy.sh --plan` lists the steps without running them. `DEPLOY-DONE` means every step passed. It takes about 25 minutes; run it in the background and read its log. The ops tests run it against a fake checkout in CI (order of the steps, and that a failure at any step stops the rest).

**Read `docs/known-pitfalls.md` before each deploy**, and add an entry the moment something new bites (what happened, the rule, the check that now catches it). It is short on purpose.

**The clickthrough also opens the guest pages** a person without a session sees: the pay link, the notice link, the rent registration link, the login page, the gate page and the resident portal address, plus a wrong token for each (which must show a plain refusal page with none of the real content, never a 500). Before each run `ops/tenant.py page-links` makes real links on the site into a file in the report folder (never printed; on the demo estate it also makes the demo notice and invitation they need). A page must answer as expected, show its own text, show no server-error text and raise no script error. A 500 on any public page fails the clickthrough, and `check_stack.sh` then fails the deploy. The resident and renter homes are covered by render tests in CI instead, because the check account is admin-only (`docs/known-pitfalls.md`).

**Why the clickthrough opens forms, not only lists.** On 18 Dec a service's permission hook answered "no objection" with `None`, which Frappe reads as a refusal: every record of every switched-on service (access codes, gates, fines, levy runs, move-outs) was refused when opened, while lists still worked, and it went unseen for ten days because no test and no check opened a record. Three things now stand against it: `estate_ops/test_service_documents.py` (CI: every doctype of every service, every role with read, service on and off, and no hook may answer `None`), the demo estate holding one record of each service doctype (`demo_seed.seed_service_records`), and the clickthrough opening one form of each in a browser after every deploy. `check_stack.sh` fails if that report is missing, older than the code on the host, or has a form that did not open.

**`ops/migrate_all.sh` is the standard path.** It takes a backup before each site (the rollback point), keeps the site in maintenance mode while it migrates, and **stops on the first failure**: that site stays in maintenance mode and its backup is the way back. Sites already migrated stay on the new release. Fallback, if you must migrate one site by hand: `ops/stack.sh exec -T backend bench --site <site> migrate` (take `ops/backup.py run <tenant>` first, and turn maintenance mode on and off yourself with `ops/tenant.py maintenance <tenant> on|off`).

Migrating may take a while on the first run after a large change. **If `check_stack.sh` reports "admin ping 502"** straight after a deploy, the admin frontend still points at the old backend: `ops/stack.sh reload-map`, then check again (the sequence above already does it). The hooks container runs the new image only after `up -d`: anything new in estavo-hooks is live from then.

**Rebuilding the manual PDFs (the last step of every release).** `python3 tools/build_manual_pdf.py` builds three files from `docs/manual` into `~/estavo-stack/manual/` (not in git): `ESTAVO-Platform-Manual.pdf` (A0 to A12, "Flexsource internal"), `ESTAVO-Client-Manual.pdf` (B0 to B12) and `ESTAVO-Resident-Guide.pdf` (B11 alone, to print). It runs inside a throwaway container of the stack image with no network, so nothing is installed on the host. Each page's footer says which commit it was built from and the date. The build **fails** if the client or resident book contains an internal term (the same list the settings reference is checked against) or if a table runs off the page, and it lists every screenshot a chapter refers to that does not exist yet (those print a "screenshot to come" box). Regenerate A12 first if a command changed (`python3 tools/gen_command_reference.py`).

**The ops runner after a release.** `ops/runner.py status`: it should answer. A release that changes `ops/runner.py` needs it restarted (stop the old one by its process id, then start it again as in A1); the cron watchdog starts it if it is down. `ops/stack.sh up -d` mounts its socket folder and key into `backend-console`, the console's own container, and into nothing else. `check_stack.sh` verifies that the shared backend sees neither, and that the console itself, arriving through the admin frontend as an operator does, can read the key and reach the socket. **If Console > Actions says the runner is "not set up" although the key exists,** the admin frontend is still routing the console to the shared backend: `ops/stack.sh admin-up`, then reload the page.

## Which checkout to read

`QUESTIONS.md`, `SESSION-SUMMARY.md` and the docs are current in **`~/estavo-main`**, which is always on `main` and is what releases are deployed from. `~/estavo` is an old working checkout (a stale feature branch): do not read the status from it. Every merge to main is followed by a deploy from `~/estavo-main`, so what you read there is what is live.

## Rollback
_Status: **Live** (no automated rollback)_

The previous image is still on the host as long as it was not removed (check `docker images`). To go back: retag the previous image as `estavo-platform:main` (`docker tag <old-id> estavo-platform:main`), `ops/stack.sh up -d`, `reload-map`, `check_stack.sh`. **A migration is not undone by this**: migrations only add; if a release changed data shape, restore from backup (A8) rather than guessing. Revert the code with a new commit on `main` (`git revert`), never a rewrite of history, and ship it through CI the same way.

## The staging sites
_Status: **Live**_

`demo-estate.flexsourceltd.com` and `rent-portal.flexsourceltd.com` are the two staging tenants (`staging: true`): test payments, demo data, a 3-month demo licence issued automatically. The console is `master.admin.flexsource.internal`. No real client is on this bench yet. A new client goes through the onboarding document (`docs/onboarding-new-client.md`); real customer tenants stay on test payments until you name the tenant for live.

## What Claude Code may and may not touch on billing-main
_Status: **Live**_

billing-main is shared with other production services. Claude Code works **only on the ESTAVO stack** (`~/estavo`, `~/estavo-stack`, compose project `estavo`). It must never stop, restart, modify, exec into or prune anything else (the other containers and services on the host, the walled garden or dnsmasq), and it takes no port that another service uses. It always passes `-p estavo` to docker compose and never uses `docker system|volume|network prune`. It never reads or prints secrets or the licence signing key, never prints a reset or Master link, signs a real client's licence only when you name the tenant, mode and period, and **asks you before anything destructive or irreversible**: dropping a site, removing volumes, deleting data. Housekeeping is done only for named targets you approve.

## Deploying with `ops/deploy.sh`
_Status: **Live**_

See the section above: one command from `~/estavo-main`, any failing step stops it, `--plan` lists the steps. Run it only for a commit whose CI is green on that exact head, and read `docs/known-pitfalls.md` first.

## The cron lines
_Status: **Live**_

Besides the nightly backup (01:30), `renew-paid` (hourly), the admin certificate check (06:15) and the runner watchdog (every minute), a weekly line rotates the logs: `10 3 * * 0 cd /home/gabriel/estavo-cron && ops/rotate_logs.sh >> /home/gabriel/estavo-stack/run/rotate.log 2>&1`. All of them run from `~/estavo-cron`, which `ops/deploy.sh` moves to the released commit.
