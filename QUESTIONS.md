## OPEN — needs Gabriel

**Q50** · reopened 24 Dec · Accountant to confirm: is VAT due on **receipt of a prepayment** (top-up, onboarding prepayment) or **on the charge** when it is debited? The build assumes on charge: VAT is debited with each charge and shown on the monthly Tax Invoice; a top-up gets a "Receipt for licence credit", not a tax invoice. Changing the answer would mean a tax invoice per prepayment.
Blocks: nothing now; the first real invoice.

**Q8** · raised 18 Dec · Paystack (asked again 23 Dec): how a refund on a **split** transaction is allocated between the main account and the subaccounts. It decides how refunds interact with the sweep, which never takes anything from a refund. Paystack has already confirmed (23 Dec) that a split group accepts several verified subaccounts with a split formula, and that dynamic splits via the API are supported.
Blocks: refunds on split payments (3w). Detail: spec 13, open decision 3.
**Q64** · raised 26 Dec · Auditor reports, under your rule (open everything about money or staff conduct, even where it names individuals; keep closed only what is personal but not financial). **Nothing is changed until you confirm this list.** The eight I had kept from the Auditor, with my proposal:

| Report | Proposed | Why |
|---|---|---|
| Subscriber Payment Log | **open** | a payment log (payers' names) |
| Staff actions on related accounts | **open** | staff conduct |
| Access Code History | closed | visitor and gate history, not financial |
| Gate Duty | closed | which guard was on which gate: personal, not financial |
| Guards without a Gate Guard record | closed | guard account housekeeping, not financial |
| Former Residents | closed | contact details of people who left, not financial (their refunds are in Refunds Due, which is open) |
| Message dry run | closed | who would get a message: personal, not financial |
| Not Opted In | closed | residents' WhatsApp status: personal, not financial |

Already open (merged 26 Dec, before your rule): Income Excluding LAWMA, LAWMA Defaulters (receivables), Vacant units (it shows the vacant charge), Ownership conflicts. **Ownership conflicts** is the one I would reconsider: it names owners but is not financial, so by your rule it should be closed; say so and I will close it. The test that every report is either open to the Auditor or on the closed list stays.
Blocks: nothing. Default if you do not answer: the list as merged (the eight stay closed).

**Q65** · raised 26 Dec · WhatsApp rates: in what unit are the `wa_rate_*` settings? As built they are **naira per message**, entered by you each time Meta changes a price. Meta prices Nigeria in **US dollars**. The options (no code change until you pick):

1. **Naira rates, as built.** You copy Meta's USD rate card into naira at today's exchange rate and enter it each time Meta changes a price. Simple, one setting per category. Weakness: when the naira moves and Meta's price has not changed, the rates go stale and the margin erodes, unless you remember to re-enter them (a re-entry is a new dated row, so it is auditable).
2. **USD rates plus a dated exchange-rate setting** (`usd_ngn_rate`). The four rates are Meta's own USD prices, entered only when Meta changes them; the exchange rate is one extra setting you update monthly (or whenever you choose). A message is priced at its category's USD rate and the exchange rate in force on its day, plus the margin. Each charge names the rate dates and the exchange rate it used. Weakness: one more number to keep current; a month with no exchange rate set is held back, with an alert, like a missing rate.

My recommendation: **option 2**. Meta's rate card changes rarely and is published in USD; the naira moves all the time and you pay Meta in dollars, so the exchange rate is the number that actually drifts, and one setting is easier to keep current than four.
Blocks: merging 3w-2 (built and tested, waiting on this).

## Rentals plan (for your review)

Now the **Rent module** (key `rentals`). Full plan: `docs/plan-rentals-module.md` on main; its 24 Dec update adds registration with NIN verification, quarterly and half-yearly rent, receipts, owner copies and the message-board notices (spec section 17), and moves the total to about 27–37 d (the table below is the older one). Its queue line is out of date: rentals now come after the licence wallet (3w) and console v2. The ESTAVO fee side of R3 is replaced by the wallet's sweep (`docs/spec-licence-wallet.md`, section 9). Q21, Q22 and Q25 are answered (23 Dec, below); Q9 is answered (e-mail only at launch).

| # | Phase | Estimate |
|---|---|---|
| R1 | Properties, building owners (dated shares, one primary), one-unit buildings, unit fields and occupancy, the payee box (bank lookup through estavo-hooks), one payee subaccount per building per environment, payee change logged, Master-only `rentals` flag | 2.5–3.5 d |
| R2 | Leases (renters, guarantor, terms, deposit recorded only, statuses, one lease per unit per date, renewals), lease documents (private, versioned, signed agreement before Active) | 3–4 d |
| R3 | Rent schedule, the invoice job, allocation order, part payments, late fees, payments to several payees (no ESTAVO fee or VAT line: that is the wallet's sweep, 3w) | 3–4.5 d |
| R4 | Rent reviews and quit notices (notice periods, reminders, holding over, PDFs) | 3–4 d |
| R5 | Move-out, settlement, exit certificate (number, QR check page, blocked while money is owed) | 2.5–3.5 d |
| R6 | Reminders, reports (occupancy, rent roll, arrears, expiries), owner statement, portal views, roles | 3–4 d |
| (2) | Rentals on WhatsApp, inside phase 2 | +2–3 d to phase 2 |

Total about 17–23.5 d (R3 shrank by 2–3 d with the licence wallet).

**Doctypes extended**: Building (owners, payee box), Unit (lettable, bedrooms, asking rent, unavailability, derived occupancy), Customer (landlord flag), Estate Settings (rentals section), Sales Invoice (lease, period), Approval Request (late-fee waiver, rent write-off).

**New doctypes**: Lease, Lease Renter, Lease Document, Lease Change Log, Rent Schedule, Rent Review, Quit Notice, Move-out Settlement, Move-out Deduction, Exit Certificate, Building Owner, Building Payee Change, Unit Unavailability, Occupancy Snapshot.

**PDFs** (client letterhead): rent invoice, Rent Review Notice, Notice to Quit, Notice of Intention to Quit, Move-out Settlement Statement, Certificate of Exit, Owner Statement.

**Conflicts with 3a and what's built**:
1. ~~ownership per unit on estates~~: settled (Q21 (b): the unit's existing owner counts as the sole owner);
2. ~~one payee per Paystack transaction~~: settled (Q22 (a): multi-split through split groups);
3. ~~fee modes against 3a's licence methods~~ and 4. ~~VAT on the fee~~: settled by the licence wallet (Q43, Q24);
5. the estate move-out stays separate and is linked;
6. the six-value occupancy beside Occupied/Vacant;
7. the switch comes with phase 5 (a Master-only flag until then); the fee is the wallet's sweep (3w);
8. WhatsApp parts follow phase 2 (Q9 (a): e-mail only at launch).

## Waiting on Gabriel's action (not decisions)

- **Paystack KYC** (you're on it with Paystack): until it clears, POST /subaccount answers 403 "Sorry, We cannot add subaccount at the moment" (the test subaccount you made on the dashboard works, see Q54). Meanwhile the staging tenants take test payments without a subaccount (3b step 2). Blocks: creating subaccounts from ESTAVO, and live payments.
- **Hooks ledger test-decrypt**: test-decrypt the newest `hooks/ledger-*.tar.age` from R2 with `age -d -i ~/.estavo/backup-age.key` (the same check you did for the site backup).
- **Monnify sign-up** (Q57, 25 Dec): you will sign up after the holidays. Monnify stays the first real NIN adapter (Dojah the alternative; final once you have signed up). The build continues against the provider interface with the test-mode provider. Not blocking anything until rentals R2 goes live.
- **WhatsApp template set** (Q12): you review `docs/whatsapp-template-set.md` separately; nothing is submitted to Meta until you approve.
- **Meta app secret**: put it in `~/estavo-stack/secrets/hooks/whatsapp_app_secret` (mode 600). Then run `ops/tenant.py whatsapp <tenant>` per tenant, which asks for the token and never prints it. When ready, point the Meta webhook to `https://hooks.flexsourceltd.com/whatsapp/webhook`. Blocks: phase 2 on real numbers.
- **Optional, `sudo apt install age`**: replaces the copy unpacked without root in `~/estavo-stack/tools/age`.

- **Staff two-factor (Q63, answered 26 Dec)**: built (see the Answered entry); it must be on before the first real estate goes live, which provisioning now does; onboarding tells new staff how to set up their authenticator app.
- **Cloudflare R2 lifecycle rule** (A8): the rule you will set: tenant prefixes and `console/` 90 days, `hooks/` at least 7 years. Not set yet; the manual says so.
- **support@flexsourceltd.com** (B0, B12): you confirm the mailbox exists.

- **Start the ops runner (console v2, 27 Dec)**: the key is made by `ops/runner.py init-key` (it writes `~/estavo-stack/secrets/sites/runner.key`, never printed; I was not allowed to create it, so you run it). Then, from `~/estavo-cron`:
  ```
  python3 ops/runner.py init-key
  (nohup python3 ops/runner.py serve >> ~/estavo-stack/run/runner.log 2>&1 &)
  python3 ops/runner.py status
  ```
  and add one line to your crontab so it comes back after a reboot or a crash: `* * * * * cd ~/estavo-cron && python3 ops/runner.py status >/dev/null 2>&1 || (nohup python3 ops/runner.py serve >> ~/estavo-stack/run/runner.log 2>&1 &)`. Then open **Console > Actions**; the first thing to try is "Show the platform settings". Details: A1 (Console actions and the ops runner).

## Answered
- **The single pause, batch 2 and 3 review items, NETAVO v1.0.1** · 26 Dec (evening) · Built on `feature/manual-fixes` (CI running): a lapsed licence and an empty credit are one pause (staff tools only; residents, new visitor codes, the gate, resident notices and scheduled jobs carry on; payments never close; DVAs are no longer deactivated); `access_code_income_treatment` and its account are Flexsource-only; the nightly backup e-mails alerts@ when a backup fails or is not uploaded; the Auditor opens the finance and unit reports (Q64); help texts for mail, backup, licence, platform-setting and the admin certificate corrected; move-out is for the Administrator and the Estate Office (B3 fixed). Verification prompt variables: **2** (the person's name and the unit), B2's \"0\" came from the generator, fixed. Message board tracking: opened and acknowledged are **live**, responses are not (A4 and B6 now agree). Staff two-factor is now required for the President, Administrator and Finance Office on every real estate (Q63 answered: authenticator app; **the e-mailed-code fallback is not supported by Frappe, which allows one method per site; a lost phone is reset by Flexsource instead**; the Estate Office cannot be optional per person, because Frappe asks per role). NETAVO design v6 replaces v5 in `docs/`. NETAVO v1.0.1 is pinned and the mock follows it. **3w-2** (WhatsApp metering and the rate table) is built on `feature/3w2-whatsapp-metering`.
- **Batch 2 review decisions** · 26 Dec · Built (branch `feature/approvals-renewal-bank`): the approver rule for a President's own request, the renewal confirmation e-mail, the Bank transfer box (**you enter the three bank settings yourself**: `ops/tenant.py platform-setting bank_name|bank_account_name|bank_account_number`, never in git); the gate fields need no move (see spec 13). **Your action after the deploy:** enter the bank details; open Estate Settings as an Estate Administrator and confirm the gate and guard fields are in the *Access codes* section.
- **Restore commands and the Scenario B drill** · 26 Dec · Built and merged (`ops/tenant.py maintenance`, `ops/backup.py restore | restore-scratch | scratch-get | drop-scratch | restore-hooks`, `ops/tenant.py paystack-reconcile`, number floors for `FLX-` and `RCT-`). The Scenario B drill on demo-estate **passed** (counts identical, a record read from the scratch site, the scratch site dropped; about an hour on the shared disk): record in `docs/runbook-data-recovery.md`, section 9. Scenario A (in place, demo-estate) and `restore-hooks --replace` (throwaway volume) were rehearsed on 26 Dec and passed (runbook section 9). The go-live blocker "restore commands plus the Scenario B drill" is cleared; **entitlements (phase 5) remain the go-live blocker.**
- **Admin channel and single sign-on: done** · 26 Dec · `admin-enforce` is ON (`ESTAVO_ADMIN_ENFORCE=1`; `ops/check_stack.sh` passes). Gabriel verified console login with 2FA on 8044, **Open** into demo-estate and rent-portal (after a fresh sign-in: the enforce restart ended his session), and that the Master account is refused on the public site. Claude confirmed on the live demo-estate through the public frontend that estate staff still sign in with enforce on: an Estate President and an Estate Administrator (throwaway users, deleted afterwards) both got HTTP 200 "Logged In" and a session as themselves. The old setup-wizard landing problem is fixed.
- **Q62** · 26 Dec · The gate on a licence hold: changed. It keeps verifying already-issued codes and logging entries (residents' security is not part of the pressure); issuing new codes and the staff tools stay blocked, notices stay stopped. Spec 9.2, the code (the manual mode is removed), tests and manual A3 are updated. **(Changed again the same evening: new codes and notices carry on too; see the single pause entry above.)**
- **Q44** · 26 Dec · Verified: you paid the test checkout `DEM-Q4422BDE29A` (₦15,300, split group `SPL_vFn0JI1Lcw`); estavo-hooks credited the sweep once to demo-estate's licence credit (entry 3, `sweep`, ₦293.54: Flexsource's ₦300 share less its proportional part of Paystack's fee) and the payment shows in the platform ledger. The client's share is confirmed from the Paystack transaction's own split: Paystack's fees ₦329.50 and Flexsource's integration share ₦293.54 of the ₦15,300.00 paid, leaving ₦14,676.96 for the client's subaccount. A completed transfer still cannot be tested in Paystack's test mode. Closed.
- **Licence and Master key backup** · 25 Dec · Done: `ops/license.py backup-keys` was run, the `.tar.age` copied to the Mac vault (`~/.estavo/key-backups/`) and test-decrypted (lists `licence/estavo-2026-1.key` and `master/master-2026-1.key`; hashes matched the live keys). The server copy and the old raw copies on the Mac are deleted. Re-run it after any key rotation (runbook section 7).
- **Q9** · 25 Dec · (a) e-mail only at rental launch; WhatsApp follows with phase 2.
- **Admin channel live** · 25 Dec · Self-signed wildcard certificate `*.admin.flexsource.internal`, SHA-256 `C4:74…1D:17`, expires 25 Jan 2028, made on billing-main from the admin TLS key; no CA. This supersedes Q32 (the internal CA). `docs/admin-channel.md` has the fingerprint check and the renewal command; `ops/admin_cert.py check` (daily cron) e-mails alerts@ 30 days before expiry. admin-enforce is still off.
- **Console landing** · 25 Dec · The console's setup wizard is marked complete (the console does no accounting, so no Company is made) and again on every migrate; the operator lands on `/console`: the tenants with an Open link. Tenant sites already complete the wizard when created.

- **Backups (off-site, test-decrypt)** · 24 Dec · R2 upload works (demo-estate test, both objects in the bucket); test-decrypt of the R2 copy on the Mac passed (SHA-256 matches, archive lists database dump, files, private files, site_config). The 18 Dec `.enc` backup is deleted. The old per-tenant keys in `~/estavo-stack/secrets/backup/` are approved for deletion but my access is denied there: you delete them (`rm ~/estavo-stack/secrets/backup/*.key`).
- **Q28** · 24 Dec · Old backup keys and the 18 Dec `.enc` backup: approved after the test-decrypt; the `.enc` is gone and you deleted the old keys in `secrets/backup/` (25 Dec): closed.
- **Queue detail** · 24 Dec · Console v2 and 3w-2 come before the Rent module, as in Q51.
- **renew-paid cron** · 25 Dec · Installed 24 Dec: hourly at :05 from `~/estavo-cron`, log `~/estavo-stack/backups/renew-paid.log`; e-mails alerts@ to you on each renewal and on failure (once per cause); `licence_auto_renew` is yours to set per client (none yet). `ops/license.py renew-paid --dry-run` shows what it would do.
- **Q50 (receipts)** · 24 Dec · Top-ups get a "Receipt for licence credit" per payment (amount, date, Paystack reference, new balance; numbered RCT-<year>-<serial>), e-mailed from billing@ to the Finance Office and President and listed on /subscription-credit; not a tax invoice. Sweeps get no individual receipts: they are itemised on the monthly statement with a monthly total. You set the tax number yourself. Built.
- **Q61** · 24 Dec · (24 Dec, later: the three VAT defaults are seeded in the ledger as dated entries, reason "initial defaults", effective 2026-12-01, so the audit trail shows what was in force from the first billing month; the tax number was set by you the same day.) VAT: Flexsource is VAT-registered; prices are quoted before VAT; the rate is a setting. Built as platform settings (`vat_registered`, `prices_include_vat`, `vat_rate`, `flexsource_tax_id`), dated and append-only, applying from the next billing month and never to issued invoices; a Tax Invoice is held, with an alert, until the tax number is set. **Waiting on you: the tax number** (in your own shell: `ops/tenant.py platform-setting flexsource_tax_id <TIN> --reason "registered TIN"`; `ops/tenant.py platform-settings` shows what is in force). Editing these from the Master console (operator role only, logged) comes with console v2.
- **Mail setup** · 24 Dec · Done. Google Workspace (`smtp.gmail.com`, app password), three roles from `smtp.env`; the three addresses are "Send mail as" aliases. Header check on the external copy: From correct, SPF pass, DKIM pass (d=flexsourceltd.com, s=google), DMARC pass, inbox. Display names: alerts "ESTAVO Alerts", billing "Flexsource Billing", resident mail "<Estate name> via ESTAVO" with Reply-To the estate office (never noreply@; if no office address is set, the support address and a logged warning); no "Sent via ERPNext" footer on any site. These last fixes are on `feature/phase3w-1-statements`, in CI.
- **Q58–Q60** · 24 Dec · Rent module (spec 17.8): guarantor required by default (client can switch it off); owner approval of applicants on by default (primary owner approves after staff review, in the owner portal or on WhatsApp; client can switch it off); legal documents (agreement, notice wording, electronic-service clause, privacy notice) are vetted offline by the client and its lawyer. ESTAVO never reviews or blocks on legal content; it enforces only configured notice periods and keeps delivery and acknowledgement records. The terms of service say the client is responsible.
- **Q21** · 23 Dec · Ownership on estate clients that enable rentals: (b) the unit's existing owner counts as the sole owner; one-unit buildings only for rental clients.
- **Q22** · 23 Dec · Several payees in one payment: (a) multi-split via split groups, the same mechanism as the sweep. Paystack confirmed (23 Dec) that a group accepts several verified subaccounts.
- **Q25** · 23 Dec · Rental go-live: (b) R1–R3 before it, R4–R6 after. Gabriel confirms the owner statements with the client.
- **Q51** · 23 Dec · Order approved: 3w-1, console v1, merge 5 and 2, 3w-2 and console v2, rentals, go-live.
- **Q52** · 23 Dec · Plans. Annual: 12 or 24 months prepaid, 10% / 15% discount, WhatsApp allowance 500 messages a month then metered, renewal invoice 30 days before expiry. Own: ₦500,000 one-off plus ₦250,000 a year maintenance, hosted by Flexsource, WhatsApp metered from the credit. All values are licence fields, editable per client.
- **Q54** · 23 Dec · demo-estate uses the test subaccount `ACCT_si5mywdww5j3wff`. Recorded 23 Dec; demo-estate's no-subaccount test mode is over.
- **Q55** · 23 Dec · The console site joins the nightly age-encrypted backup.
- **Q47–Q50** · 23 Dec · Build with placeholders. Defaults: 2 prepaid months, 7-day grace, billable units = occupied units with the licensed count as the floor. Prices and the VAT check come later.
- **Paystack's answers** · 23 Dec · Split groups take several verified subaccounts; Paystack forbids escrow or holding third-party funds. Our design complies: client money settles to client subaccounts, and the licence credit holds only Flexsource's own prepaid fees. **Wording rule: in code comments, docs and anything a customer reads, call it "prepaid subscription credit" or "licence credit", never "wallet"** (internal names may stay). Gabriel is switching Paystack to a Registered Business with the corporate payout account; subaccount creation follows approval.
- **Q56** · 21 Dec · Merges: phase 6 (with phase 4, the generic release, and 5r, the rental defaults, which it contains) merged and tagged `phase-6-2026-12-21`; phase 7 merged and tagged `phase-7-2026-12-21`, CI green each. The 01:30 backup cron is installed and was run once through its exact command: age-encrypted, verified. Phase 4's service users now use `@estavo.example` (Frappe rejects `.invalid`). `estavo_alert_email` is set to your address; staging cannot send e-mail yet (see Waiting).
- **Q43** · 21 Dec · Rentals under the licence models: answered by the licence wallet spec (`docs/spec-licence-wallet.md`, section 9): rentals use the same wallet, basis `percent_of_rent` swept from each online rent payment (or `flat` for a landlord paying a negotiated fee offline); fee modes 1 and 2 are dropped; no ESTAVO line ever appears on a renter's invoice.
- **Q42** · 21 Dec · SUPERSEDED by the licence wallet: there is no ESTAVO fee line on any resident's or renter's invoice.
- **Q41** · 21 Dec · SUPERSEDED by the licence wallet: the billable unit is the client's unit (rule in the signed licence, Q49); there is no resident lockout.
- **Q40** · 21 Dec · Where the fee schedule lives: answered by the licence wallet spec, section 2: every price and rule is a field of the **signed licence** (Master-only), and the client's approval record (who, date, document) lives in the registry; `ops/license.py` refuses to issue a licence without it.
- **Q39** · 21 Dec · SUPERSEDED by the licence wallet: there are no fee-only resident payments; a client's own top-up is a payment to Flexsource's main account with the purpose "licence top-up" (spec section 8).
- **Q46** · 20 Dec · Single sign-on for operators (phase S): built, tested end to end on the stack (console site, 2FA login, tenant sign-in, revoke, central removal, the rules on) and merged (3032eb0). Deployed; usable once the admin channel is live.
- **Q45** · 20 Dec · Phase A, the admin channel: built, merged (ea5ff8e) and tested end to end on loopback with the rules off and on (Master links only on the admin channel, a forged header changes nothing, estate users unaffected). Deployed with the rules off.
- **Q38** · 20 Dec · Proportional bearing: tested in test mode with your split group and subaccount (results in spec 9.5). A per-payment split group (`POST /split`, flat shares, all-proportional) attached by `split_code` works on initialize and on `/charge` (card and transfer); the dynamic `split` object is ignored by `/charge`. On ₦15,300 (estate ₦15,000, Flexsource ₦300) with Paystack's test fee of ₦329.50: the estate bore ₦323.04 and Flexsource ₦6.46, so the estate nets ₦14,676.96 and Flexsource ₦293.54. With your 90/10 group on ₦10,000 and a ₦250 fee: the estate bore ₦225, Flexsource ₦25. The old mechanism (subaccount + ₦300 charge) leaves the whole fee on the estate. Open: Q44.
- **Q23** · 20 Dec · Superseded by the licence wallet (21 Dec); rentals use `percent_of_rent` (Q43).
- **Q24** · 20 Dec · VAT on the ESTAVO fee: it applies; the rate (`vat_percent`, default 7.5%) is a field of the signed licence and VAT is on Flexsource's own monthly invoice to the client (licence wallet spec, sections 2 and 7).
- **Q37a** · 20 Dec · Split design: keep the per-payment split (Q37 = a), with the safeguards (phase 3e). Flexsource is always in the collection path. (The 20 Dec models A, B, C of spec 9.5 were superseded on 21 Dec by the licence wallet; the open points are now Q47–Q52.)
- **Q36** · 20 Dec · Bank transfer: permanent DVAs need BVN, so they are not used; build Pay with Transfer (a one-time account shown on our own page, flow as in Squad). Spec section 6 and 13, phase 3c (about 2–2.5 d) in section 14. The DVA code stays, switched off, until you say to remove it.
- **Q35** · 20 Dec · Test payment on demo-estate: three card payments went through Paystack checkout, hooks routed and forwarded them, the site posted three Payment Entries ("Paystack (Test)") and the ₦10,000 invoice is Paid. The no-subaccount note was recorded on each share.
- **Q34** · 19 Dec · Reset and Master links: never printed in my output again; you run `ops/tenant.py reset-link` and `ops/master.py link` yourself. The access branch is merged (c45a2a8) and deployed.
- **Q33** · 19 Dec · Queue approved: A+S → merge 6, 4, 5r, 7 → console v1 → merge 5, 2 → console v2 → rentals R1–R6 → go-live → 3a.
- **Q32** · 19 Dec · Q26, admin TLS: internal CA, key on your Mac. **Superseded 25 Dec** by the self-signed wildcard certificate (no CA).
- **Q31** · 19 Dec evening · Order: current activity → 3b → admin channel + SSO → console v1 → console v2 → rentals R1–R6, with 4, 5r, 6 (+ cron), 7, 2, 5, 3a merged as their suites pass. Specs for SSO (4.4) and the console (4.2), decisions (13) and estimates (14) merged 1de048e; my view on the order is in the 19 Dec evening report.
- **Q30** · 19 Dec · DOCKER-USER rule: not applied. The 10.100.56.0/24 subnet is behind the gateway firewall at 10.100.56.1, which admits only what you allow. Recorded in spec 13 (decision 4a) and `docs/npm-cloudflare-hooks.md`.
- **Q29** · 19 Dec · Admin channel: Master and Flexsource administration only on a private channel on 10.100.56.12, separate port, never via NPM/Cloudflare or Twingate. Port **8044**. Spec 4.3, 13 and 14 (phase A, about 4–5 d), merged 0d2ef37; building after 3b.
- **Q27** · 19 Dec · 3b: merge once CI is green, then redeploy hooks. Merged and tagged `phase-3b-2026-12-19` (dcc56c7).

- **Q20** · 19 Dec · Rentals Q-R2 (part-period billing when a quit date falls mid-period): default, **no**. Recorded in `docs/plan-rentals-module.md`; rentals spec 16.
- **Q19** · 19 Dec · Rentals Q-R1 (money owed at move-out): default, the exit certificate is **blocked** until the balance is cleared. Recorded in `docs/plan-rentals-module.md`; rentals spec 16.
- **Q15** · 19 Dec · Upgrade the staging sites to main and migrate: yes, after a local `bench backup --with-files` of each (done: 1.1 MiB dumps plus files, checked). Both migrated on 19 Dec.
- **Q18** · 19 Dec · Decision 4 corrected (Kingsbay model): the VPS firewall admits only Cloudflare to NPM, so hooks trusts `CF-Connecting-IP` from NPM; no NPM Advanced config, `http_top.conf` or skip rule; VPS firewall ranges rechecked yearly. A tagged request arrived from **100.67.133.46**, so `ESTAVO_NPM_ADDRESS=100.67.133.46`; option C is not needed. Recorded in spec 4.1 and 13 and in `docs/npm-cloudflare-hooks.md`.
- **Q17** · 19 Dec · Deploy hooks on 8043 now: yes. Deployed on image `estavo-platform:main` (own `ESTAVO_HOOKS_IMAGE`; the sites are still on `:dev`). Key mode reported: test.
- **Q16** · 19 Dec · NPM → billing-main path (decision 4a): option C. Router 10.100.56.1 allows only NPM's 100.x to 8042-8043; billing-main's DOCKER-USER allows only 10.100.56.1; `ESTAVO_NPM_ADDRESS=10.100.56.1` once a tagged request confirms it; option A (Tailscale on billing-main) is the fallback. Recorded in spec 13 (decision 4a) and `docs/npm-cloudflare-hooks.md`, merges 8c7d458 and 433827b.
- **Q14** · 19 Dec · Licence hold (decision 6): (a) keep 9.2. Invoices are raised silently, payments post at once, and the suspension jobs pause. Payment receipts to residents are allowed during hold; every other notice is blocked. Recorded in spec 9.2 and 13 (decision log; open decision 6 settled), commit f39c9eb on feature/phase1a-hold-receipts.
- **Q13** · 19 Dec · Hooks behind Cloudflare (decision 4): (a) proxied, orange cloud. Cloudflare-range and `X-Real-IP` check in hooks; Cloudflare skip-challenge rule for `/paystack/webhook` and `/whatsapp/webhook`; NPM access list of Cloudflare's ranges only. Recorded in spec 13 (decision log; open decision 4 settled), commit f39c9eb; the code is on feature/phase3-dva-cutoff.
- **Q11** · 19 Dec · Should the President approve every unit charge change? No. Only charge or levy definitions, plus waivers, discounts, write-offs and refunds above the threshold. Set-up, schedule moves and occupant changes need no approval. Recorded in spec 10 and 13 ("19 Dec, 1b"), merged in acb65ad.
- **Q10** · 19 Dec · Is port 8043 final for hooks? Yes. Recorded in spec 4.1.
- **Q7** · 19 Dec · Kingsbay number: skipped.
- **Q6** · 19 Dec · Short-let and change of ownership on new estates: entitled, off by default. Recorded in spec 8.1, on feature/phase5-entitlements.
- **Q5** · 19 Dec · Nightly backup cron: yes, `30 1 * * *`. **Installed 21 Dec** (from `~/estavo-cron`, a fixed checkout of main). Recorded in spec 11.
- **Q4** · 19 Dec · Backup encryption: age to one Flexsource public key; the private key is never on the server; per-tenant R2 prefixes are kept. Recorded in spec 11 and 13, commit 9de9f6b (phase 6).
- **Q3** · 19 Dec · WhatsApp templates (decision 1): draft a generic `estavo_*` set for review, not submitted to Meta. Recorded in `docs/whatsapp-template-set.md`, commit ac3d9e0 (phase 2). Review is Q12.
- **Q2** · 19 Dec · DVAs at the licence cut-off (decision 5): deactivate at cut-off, reactivate on renewal. Recorded in spec 6 and 13, commit 348c051 (feature/phase3-dva-cutoff).
- **Q1** · 19 Dec · Hooks public hostname: `hooks.flexsourceltd.com`, via NPM to 10.100.56.12:8043, Paystack webhook `https://hooks.flexsourceltd.com/paystack/webhook`. Recorded in spec 4.1.

## Status

Updated 25 Dec.

| Phase | Branch | State |
|---|---|---|
| 1, 1a, 1a follow-up, 1b (+ login fix), 3, 3d | | **merged** 18-19 Dec |
| CI | feature/ci-triggers | **merged**: pull requests, main and ci/** only, docs skipped, superseded runs cancelled |
| 3b | feature/phase3b-paystack-test | **merged**, tag phase-3b-2026-12-19 |
| 3c | feature/phase3c-pwt | **merged**, tag phase-3c-2026-12-20: Pay with Transfer on our own page |
| 3e | feature/phase3e-safeguards | **merged**, tag phase-3e-2026-12-20 |
| A | feature/phaseA-admin-channel | **merged and LIVE, admin-enforce ON** (26 Dec): self-signed wildcard certificate; console, SSO and estate-staff sign-in verified |
| S | feature/phaseS-sso | **merged and working**; operator login works; console landing page at `/console` (25 Dec) |
| 4, 5r, 6 | feature/phase6-ops | **merged** together, tag phase-6-2026-12-21; backup cron installed |
| 7 | feature/phase7-staging | **merged**, tag phase-7-2026-12-21; demo data being loaded on the two staging sites |
| Backups | feature/backup-hooks-ledger | **merged** (25 Dec): the ledger is in the nightly backup and R2 (`hooks/`); runbook `docs/runbook-data-recovery.md`; restore commands not built yet |
| 3a | feature/phase3a-tech-fee | **retired**, superseded by 3w (never merged) |
| 3w-1 | feature/phase3w-1-* | **merged and deployed** (24 Dec, tags phase-3w-1-2026-12-24, phase-3w-1b-2026-12-24): licence credit, sweeps, VAT, statements, receipts, renewal invoices with pay links and reminders, renew-paid cron. 3w-2 (WhatsApp and NIN metering) follows console v1/v2 |
| 8 | feature/console-v1 | **console v1 merged and deployed 26 Dec** (tag phase-console-v1-2026-12-26): read-only screens for clients, credit, statements, receipts, platform settings and books, with Open; the rate table and health panel are Coming. v2 (actions, platform settings) after; then restore commands and the Scenario B drill (a go-live blocker) |
| Rehearsals | (runbook section 9) | **done 26 Dec, both passed** (Scenario A on demo-estate; `restore-hooks --replace` on a throwaway volume). Also noted: rename `squad_transaction_ref` in a future migration |
| 5 | feature/phase5-entitlements | **merged** (26 Dec, with phase 2; see CI and deploy): signed entitlements, `ops/features.py`, services entitled by grant. The go-live blocker clears once each tenant has its signed list (`ops/features.py ensure` for staging) |
| 2 | feature/phase2-whatsapp | **merged** (26 Dec, inside the phase 5 merge): WhatsApp per tenant, built and off by default; needs the Meta app secret and your template review (Q12) before anything is sent |
| NETAVO | docs/spec-netavo-integration.md | **designed (26 Dec), not to be built**: waits on phase 5 (entitlements) and a NETAVO sandbox; the NETAVO Open API is still a draft. Registry support for `features: [isp_netavo]` is added only when phase 5 lands. No change to the queue |
| R | docs/plan-rentals-module.md | plan on main (Q21, Q22, Q25, Q9 answered); after 3w-2 and console v2; no real client until the restore drill passes |
