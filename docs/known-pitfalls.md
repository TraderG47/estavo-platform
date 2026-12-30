# Known pitfalls

Lessons that have bitten us. **Read this before each deploy, and add to it the moment something new bites.** One entry each: what happened, the rule, and the check that now catches it (if there is one). Newest first.

## Deploys

- **`up -d` is not enough: run `ops/stack.sh admin-up` after it.** The console's own container (`backend-console`) is separate and keeps the old templates until `admin-up` runs. *Rule:* a deploy is build, `sync`, `up -d`, **`admin-up`**, migrate, reload map, cron update, checks. The deploy script does it in that order.
- **The cron checkout must land on the release.** `~/estavo-cron` is what the scheduled jobs run. A deploy that does not update it leaves cron on old code. *Rule:* the deploy fails with `CRON-CHECKOUT-NOT-AT-RELEASE` if its HEAD is not origin/main.
- **A stray `.py` file in the deployed tree makes `check_stack` fail** ("clickthrough report older than the code"). *Rule:* never edit in `~/estavo-main` during a deploy; work in a feature worktree.
- **`git add -A` takes untracked files from whatever branch you are on.** A test file for one branch was committed into a different branch's fix because it was untracked when I switched. *Rule:* name the paths (`git add <paths>`) whenever more than one branch's work is in the tree, and never switch branches while a site-test run is reading the worktree (the run's result is then meaningless: rerun it).
- **A site-test run on this host needs the test site's mail and gateway set aside.** The gateway account's change log e-mails the System Managers at once under tests, and this host's test site has no outgoing account (CI does), so a payments test fails in `setUp` here with "Email Account not setup". Patch `estate_ops.payments.gateway.email_system_managers` before `super().setUp()`.
- **A test that creates accounts, groups or items can commit (DDL), so its leftovers outlive the rollback** and the next run sees them (a fixed company name makes it worse). Make them before the test's own data, and count what the test itself made instead of everything in the company.
- **A new scheduled job that can send a message must be listed in `utils/message_dry_run.py`** (or excluded with a reason), or CI fails `test_every_scheduled_job_is_either_listed_or_excluded_on_purpose`.
- **Do not run two site-test runs on the same test site, and do not switch branches in a worktree while a run reads it.**
- **`test_roles` shows 6 failures on this host's test site, and the same 6 fail on plain main.** CI passes them. Compare with main before blaming a change.

## Frappe

- **Frappe rejects `.invalid` e-mail addresses outside tests** (`frappe.in_test` skips the check, so tests passed). The first check-account deploy failed its migrate on both staging sites. *Rule:* use `@estavo.example` for made-up addresses that must be saved. *Check:* `estate_ops/test_check_account.py` runs once with `frappe.in_test` patched to False.
- **A hyphenated Python page file name makes the page answer 500** (`www/rent-apply.py`). *Rule:* the file has no hyphen (`rentapply.py`); the hyphenated address goes in `website_route_rules`. *Check:* the render tests go through Frappe's `get_response`, and the clickthrough opens the rent registration link.
- **`has_permission` hooks must return True or False, never None.** Frappe treats a falsy answer as a refusal, so "no objection" is `True`. The 18 Dec fault refused every form of a switched-on service while lists still worked. *Check:* `estate_ops/test_service_documents.py` opens a record of every service doctype per role.
- **`frappe.db.commit()` inside a function leaks test data.** Patch it in tests.
- **One active Contact per phone number.** Reuse the existing Contact instead of inserting a second.
- **A file attach follows the parent document's read permission.** A Guest cannot `save_file`; insert the File with `ignore_permissions` where a guest legitimately uploads.
- **JSON `options` hold real newlines, not a literal `\n`.**
- **A lettable unit, a notice, an invitation: a seed that can fail must not stop the rest.** Seeds use a savepoint per record and name what they skipped.

## Checks and tests

- **Do not assert an HTTP status you have not seen.** The first run of the guest-page checks expected 404 or 410 for a wrong pay, notice or registration link, because the page code sets that status; the live pages answer 200 (Frappe ignores `http_status_code` set in a www page's `get_context`). The check now asserts what matters: a plain refusal page that shows none of the real content, and never a 5xx.

- **A check that only takes a screenshot proves nothing.** It must assert: a status, text the page must show, no script error, no server-error text. A page that renders the login screen instead of the page you wanted also "loads".
- **A check that signs in with a Master link trains everyone to ignore the alert.** Every Master link use mails alerts@, and checks did it several times a day. *Rule:* automated checks use the check account (staging only) and never `master.py open|link`. *Check:* a test fails if a check script calls them.
- **The check account is admin-only: it signs in only on the admin name** (`https://<tenant>.admin.flexsource.internal:8044`). Guests and residents are on the public name. The clickthrough maps both.
- **Dropping a step from a script can silently drop the only test of a behaviour** (the "Master link works once" test lived in `check_stack`). Before removing a check step, name where the behaviour is tested now.
- **The clickthrough cannot open the resident or renter home** (the check account is admin-only and a resident sign-in would use a login link). Those pages are covered by the render tests (`portal/test_resident_pages.py`, `rentals/test_apply_page.py`) in CI. When a renter portal page is built, add its render test in the same change.
- **Wrong-pause assumption:** a lapsed licence and an empty credit are the same pause. Only staff tools pause; residents, codes, the gate, notices, scheduled jobs and payments carry on. Test both causes.

## Secrets and wording

- **Never print, `cat` or `ls` anything under `secrets/`.** Commands take secrets on standard input or from a file the tool reads itself, and print only JSON status.
- **Bank details never go in fixtures, tests or docs.** Tests use obviously fake values.
- **Customer-facing text says "prepaid subscription credit" or "licence credit", never "wallet".** The manual's PDF build fails on internal terms in Book B.
- **No path may let Flexsource's main Paystack account receive a client's share.**
- **A demo or check record made through the document's own rules fails on an estate that does not offer that service** (a demo lease needs Rentals switched on and the frequency offered, which the demo estate does not have). Seed such a record with `doc.flags.ignore_validate` and every required field set by hand, and test the seed on a site that does not offer the service (the render test in `test_demo_seed.py` does).
- **`git checkout <file>` throws away every uncommitted change in that file, not just the one you meant to undo.** To undo one edit, reverse that edit; before any checkout of a file, `git diff <file>` and commit what you want to keep.
- **A new guest page needs its check link in the same change**: `demo_seed.page_links`, the markers in `ops/clickthrough.py`, a wrong-token entry, and the render test. A page nobody opens after a deploy is a page whose 500 nobody sees.
- **A check record that expires is a time bomb.** The demo notice link passed on 29 Dec and failed on 30 Dec because the notice left the board after its visible-until date. `demo_seed.page_links` now renews the notice's visibility on every run, and the render test kills the notice first to prove the link comes back. Any seeded record a check depends on must be refreshed by the same code that hands out its link.
- **A `check_stack` failure line that quotes a body may be quoting the previous request's body.** On 30 Dec the rent-portal check-account sign-in reported "-> 000 Invalid login credentials": the code 000 means curl got no HTTP answer at all, and the text was left over from the request before (the check account's expected refusal on the public path). The Activity Log showed the admin-channel login had succeeded a second later, from 10.100.56.12 only, so the credentials were never wrong; the response simply did not reach curl (cause of the dropped answer not found). `check_stack` now empties the body before each request, retries a no-answer once out loud, and says "no response (curl exit N)". Every no-answer is also written, with its time and the last 60 seconds of the admin frontend's, the consoles' and the backend's logs, to `~/estavo-stack/check-stack-retries.log`: if it happens again (it has, in a Master link check and in this one), read that file for the moment first (worker restarts, keepalive, timeouts) before widening anything. Read the code first: 000 is the network, not the account. The deploy does not rotate the check account's password (it re-sets the same one; `--rotate` is the only way it changes) and the sign-in ran over an hour after that step, so there was no race.
- **A GET must never record evidence.** Mail filters, link previews and security scanners follow every link in a message, so "the page was fetched" proves nothing about a person. Anything that counts as delivery, acceptance or consent is recorded only by a POST after the person confirmed who they are (a code, or a portal sign-in): `rentals/notice_gate.py`. The test for a new personal-link page is "a bare GET leaves the record untouched, however often it happens".
- **A new site has one fiscal year, so the first billing run of the next January fails.** ERPNext's setup makes only the current calendar year; a client provisioned in December could not post the 1 January invoices ("not in any active Fiscal Year"), every unit failed, and the error log held only the unit's name. Found in the go-live rehearsal (31 Dec 2026). `estate_ops.utils.fiscal.ensure` now makes this year and the next after every migrate and every day, and the billing failure log keeps the traceback. In a rehearsal, bill the NEXT month as well as this one.
- **`log_error(message=...)` replaces the traceback.** Pass the context and `frappe.get_traceback()` together, or the Error Log will name the record and not the cause.
