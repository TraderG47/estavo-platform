# ESTAVO — Data Recovery Runbook

**Owner:** Gabriel Adeyemo (Flexsource Solutions Limited)
**Status:** v2, 26 Dec 2026. The restore commands are built (`ops/restore.py`, used through `ops/backup.py` and `ops/tenant.py`); the drill record is in section 9.
**Applies to:** the ESTAVO multi-tenant stack on billing-main (10.100.56.12), compose project `estavo`. This runbook does **not** cover Kingsbay, which stays on its own repo.

---

## 1. What is backed up, and where

| Item | Backed up? | Where |
|---|---|---|
| Each tenant site: database, public files, private files, site_config (incl. `encryption_key`) | Yes, nightly 01:30 | Local: `~/estavo-stack/backups/<tenant>/*.tar.age` (newest 14). Off-site: R2 bucket `estavo-backups/<tenant>/` (ESTAVO Cloudflare account) |
| Console site (master.admin.flexsource.internal) | Yes, nightly | Same as tenants |
| estavo-hooks ledger (licence credit, invoices, receipts, statements, platform settings, VAT; one SQLite file, `/data/ledger.sqlite` in the `hooks-data` volume) | **Yes, since 24 Dec 2026.** It was *not* in the nightly job before; `ops/backup.py run --all` now includes it as the set `hooks`. SQLite's online backup makes a consistent copy while hooks runs, the copy passes `PRAGMA integrity_check` before it leaves the container, then it is packed and age-encrypted like a site. First run 24 Dec 22:27, confirmed in R2. | Local: `~/estavo-stack/backups/hooks/ledger-<stamp>.tar.age` (newest 14). Off-site: R2 `estavo-backups/hooks/`. The archive holds one file, `ledger.sqlite`. Paystack keys and tokens are *not* in it (section 7) |
| Secrets: `~/estavo-stack/secrets/` (smtp.env, Paystack keys, rclone.conf, admin TLS, licence signing key) | **No, by design** | Re-created by hand from Apple Passwords (section 7) |
| Code | Not needed | GitHub `TraderG47/estavo-platform` (main) |

Every backup is a tar archive encrypted with **age** to one Flexsource public key, with a `.sha256` file beside it.

**The private key** (`backup-age.key`) is **never on billing-main**. Copies:
1. Gabriel's Mac: `~/.estavo/backup-age.key`
2. VirtualBox host: `~/.estavo/backup-age.key`
3. Apple Passwords, as a secure note

> If all three copies are lost, **no backup can ever be read**. Check once a quarter that all three are still there.

---

## 2. When to restore

Restore only when one of these is true:

| Situation | Action |
|---|---|
| A tenant's site is corrupted, or data was wrongly deleted in bulk | **Scenario A**: restore that tenant |
| One record or document was deleted, and the rest of the site must keep today's data | **Scenario B**: restore to a scratch site and copy the record back |
| billing-main is lost (disk, host, compromise) | **Scenario C**: rebuild the host, then restore all tenants |
| The local backups are gone too | Use the R2 copy, same steps |

**Before restoring any live tenant:**
- **Decide the restore point.** Pick the newest backup from *before* the problem. Note its timestamp.
- **Accept the loss window.** Anything entered after that backup is lost unless it is re-entered by hand. Payments are the exception: Paystack keeps its own record (section 6).
- **Tell the client.** Notify the client's Finance Office and President before the restore and again after it. Say which date the data goes back to.
- **If personal data was exposed** (a breach, not just a loss), the Nigeria Data Protection Act 2023 may require notifying the NDPC within 72 hours. Check with your lawyer.

---

## 3. Get the backup (on the Mac)

### 3a. From R2 (off-site)
In the Cloudflare **ESTAVO** account, go to R2 → `estavo-backups` → `<tenant>/`. Download **both** files: `….tar.age` and `….tar.age.sha256`.

The dashboard renames the files to `<tenant>_<original-name>`. That doesn't matter.

### 3b. Or from billing-main (local copy)
```
ssh gabriel@10.100.56.12 'ls -t ~/estavo-stack/backups/<tenant>/*.tar.age | head -5'
scp gabriel@10.100.56.12:~/estavo-stack/backups/<tenant>/<file>.tar.age* ~/Downloads/
```

### 3c. Verify integrity
```
cd ~/Downloads
shasum -a 256 <file>.tar.age
cat <file>.tar.age.sha256          # the two hex strings must be identical
```
If they differ, **stop**. The file is damaged. Use the next-older backup, or the other copy (R2 or local).

### 3d. Check that it decrypts
The `age` binary is at `~/Downloads/age/age`, or `~/.estavo/age/age` if you moved it. Use the darwin-**arm64** build.
```
./age/age -d -i ~/.estavo/backup-age.key <file>.tar.age | tar -tvf -
```
Expected contents:
```
…-database.sql.gz
…-files.tgz
…-private-files.tgz
…-site_config_backup.json
```

---

## 4. Send it to billing-main without exposing the key

The private key stays on the Mac. Decrypt on the Mac and stream the archive over SSH. The decrypted data travels only inside the encrypted SSH session and is never written to the Mac's disk.

```
ssh gabriel@10.100.56.12 'umask 077; mkdir -p ~/estavo-restore'

./age/age -d -i ~/.estavo/backup-age.key <file>.tar.age \
  | ssh gabriel@10.100.56.12 'umask 077; cat > ~/estavo-restore/<tenant>-restore.tar'
```

Then delete the downloads from the Mac:
```
rm -P ~/Downloads/<file>.tar.age*
```

`~/estavo-restore/` on billing-main is mode 700 and readable only by you. It now holds **plaintext** data, including the site's database password and encryption key. Section 8 shreds it after the restore.

---

## 5. Restore

### Scenario A — restore one tenant in place

1. **Freeze the tenant.** Put the site in maintenance mode so nobody enters data during the restore (and do not run `ops/provision_tenant.sh` on it meanwhile: provisioning turns maintenance off for an `active` tenant):
   `ops/tenant.py maintenance <tenant> on`
2. **Snapshot what's there now**, even if it's broken. It may hold entries made after the backup. The restore command does this itself first (a copy named `...-pre-restore.tar.age`, uploaded to R2 and **never pruned**, so remove it by hand when you no longer need it); to do it separately: `ops/backup.py run <tenant> --label pre-restore`.
3. **Restore:**
   `ops/backup.py restore <tenant> ~/estavo-restore/<tenant>-restore.tar --confirm-site <the tenant's site name, typed in full>`
   It:
   - refuses unless the site is frozen and the site name matches exactly, and refuses an archive that is still encrypted, incomplete or that holds an unsafe path;
   - takes the pre-restore snapshot (skip with `--no-snapshot`, not recommended);
   - unpacks inside the backend container and runs `bench --site <site> restore <database.sql.gz> --with-public-files … --with-private-files …`, with the database root password read inside the container (never passed through the host);
   - puts back `encryption_key` from `site_config_backup.json`, read inside the container and never printed. **Without the matching key, every stored password and API secret on the site is unreadable;**
   - runs `bench --site <site> migrate`, removes the plain copy from the container and **leaves the site frozen**.
4. **Check:** log in through the admin channel. Then check the latest invoice and receipt dates, a few resident records, and that the licence status reads correctly.
5. **Reconcile payments** (section 6).
6. **Unfreeze:** `ops/tenant.py maintenance <tenant> off`
7. **Tell the client** it's done, and which date the data is back to.

### Scenario B — recover one record without rolling back the site

1. `ops/backup.py restore-scratch <tenant> ~/estavo-restore/<tenant>-restore.tar`
   This restores into a temporary site, `<tenant>-scratch.estavo.invalid`, next to the live one (a name that resolves nowhere, so **it is not reachable from a browser at all**: read it with the command below). It sends no mail, no WhatsApp and no Paystack calls: e-mail is muted, its scheduler is paused, it holds none of the live site's tokens, and the backup's encryption key is deliberately **not** put back, so its stored passwords and API secrets are unreadable. The live site is not touched and need not be frozen.
2. Find the record in the scratch site: `ops/backup.py scratch-get <tenant> "<DocType>"` lists the newest 20 (`--limit N`), `--name "<record name>"` prints one record in full as JSON. Put it back in the live site with Frappe's Data Import, or by hand from the JSON. (This prints data to your terminal: run it yourself, not in a shared chat.)
3. `ops/backup.py drop-scratch <tenant>` removes the scratch site and its database. It refuses any name that is not exactly `<tenant>-scratch.estavo.invalid`, so it can never drop a tenant's own site.

### Scenario C — billing-main is lost

1. Rebuild the host: Docker, Tailscale, the 10.100.56.12 address, firewall.
2. `git clone` estavo-platform, create `~/estavo-stack/.env` (the names in section 7), then `ops/build_image.sh main`, `ops/stack.sh sync` and `ops/stack.sh up -d` (the deploy steps of manual A10).
3. Re-create `~/estavo-stack/secrets/` from Apple Passwords (section 7).
4. Restore **estavo-hooks first**: licences, ledger and routing depend on it. First check the decrypted ledger backup (changes nothing; prints its integrity and the highest `FLX-` and `RCT-` numbers in it): `ops/backup.py restore-hooks ~/estavo-restore/ledger-<stamp>.tar`. Then replace the ledger, naming the highest numbers you know were already sent to clients (from the e-mail log, or the `numbers` command on a ledger you can still read): `ops/backup.py restore-hooks <file> --replace --confirm-host billing-main --floor FLX-2027:123 --floor RCT-2027:45 --reason "why"`. It stops the hooks services, keeps the old ledger beside the new (`ledger.sqlite.pre-restore-<stamp>` in the hooks-data volume), puts the file in place, records each floor, and starts hooks again.
5. Restore the console, then each tenant (Scenario A, steps 3–4, for each). Freezing is unnecessary on a fresh host. The console runs in its own container (`backend-console`): `ops/stack.sh sync` makes `secrets/runner/`, and the ops runner's key is **not** in any backup (it signs nothing durable): on a rebuilt host run `ops/runner.py init-key` (Gabriel), start the runner, and `ops/stack.sh up -d`.
6. NPM on the webcontrol VPS needs no change if the host keeps the same IP and ports.
7. Re-install the cron jobs from `~/estavo-cron`: backup, renew-paid.
8. Run one backup immediately and confirm that it reaches R2.

---

## 6. After a restore: payments and money

Paystack has its own record of every payment, so nothing paid is ever lost. Payments made after the restore point may be missing from ESTAVO, though.

- `ops/tenant.py paystack-reconcile <tenant> --since <restore point, YYYY-MM-DD or YYYY-MM-DDTHH:MM>`
  Lists the successful Paystack payments of that tenant since then that no stored event records (read-only). Add `--apply` to re-apply each one through the same path as a webhook (stored, shares and sweep recorded, forwarded to the site). It is safe to repeat: once an event is stored the payment is no longer missing. A payment that was Flexsource's own money (a top-up or an invoice paid on Paystack) is listed but needs a person if the ledger that started it was lost.
- **Licence credit:** if estavo-hooks was restored, run the same reconciliation for top-ups and sweeps. Check that `ops/tenant.py wallet <tenant>` agrees with the latest statement.
- **Invoice numbers** (`FLX-`, `RCT-`) must never be reused. If a restore rolls the counter back, record a **floor** so the next number is above the highest one already sent: `restore-hooks --floor` does it as part of the restore, or later with the hooks CLI `number-floor FLX 2027 123 --reason "…"`; `numbers` shows the highest issued and every floor. A floor is only ever added, never changed.

---

## 7. Secrets to re-create by hand (Scenario C)

Keep each one in Apple Passwords. Re-create each file in your own SSH session with `umask 077`, `nano`, then `chmod 600`. Never paste them into chat or Claude Code.

Files under `~/estavo-stack/secrets/` (the directory is mode 700; each file 600 unless noted):

| File | Contents / how to re-create |
|---|---|
| `sites/smtp.env` | smtp.gmail.com:587, the estavo@ app password, From addresses (by hand) |
| `rclone.conf` | remote `r2`: R2 access key, secret, endpoint (by hand) |
| `hooks/paystack-test.env`, `hooks/paystack-live.env` | one line each, `PAYSTACK_SECRET_KEY=…`. Re-create with `ops/tenant.py paystack-key test` / `live` (prompts, never echoed). Test and live are separate files |
| `hooks/sites/<site>.token` and `sites/<site>.hooks-token` | per-site token pair between a site and hooks. Generated by the tooling, not typed: re-issue with `ops/tenant.py hooks-credential <tenant>` for each tenant and `ops/console.py hooks-credential` for the console (add `--rotate` to make new ones) |
| `admin-tls/admin.crt`, `admin-tls/admin.key` | re-issue: `ops/stack.sh admin-csr`, sign on the Mac's CA, put `admin.crt` back |
| `admin-channel`, `admin-nginx/channel.conf`, `db_root_password`, `sites/<site>.admin` | generated by `ops/stack.sh sync` / provisioning; on a new host they are new values (restored databases carry their own users) |

**Outside `secrets/`, and not backed up by anything yet:**

| Path | Contents |
|---|---|
| `~/.config/estavo/licence/<kid>.key` | Ed25519 licence signing key (PEM, mode 600, only `ops/license.py` opens it). The public half is in `estate_ops/licensing/keys.py`, so existing licences keep verifying. **If the key is lost no licence can be renewed or issued; every client would need a new key and a re-signed licence.** Proposal below |
| `~/.config/estavo/master/` | the Master link signing keys (`ops/master.py`). Losing them only means re-keying: operators get new links |

**Offline copy (done 25 Dec):** `ops/license.py backup-keys > estavo-keys-<date>.tar.age` packs the licence and Master key files and encrypts them with age to the backup recipient, writing to stdout only (it refuses a terminal), so the keys never appear in plain form on disk or in output. The file was copied to the Mac vault (`~/.estavo/key-backups/`), test-decrypted there (it lists `licence/estavo-2026-1.key` and `master/master-2026-1.key`, and the hashes matched the live keys), and the server copy was deleted. It decrypts only with `backup-age.key`, so there is no new secret to guard. **Re-run `backup-keys` after any key rotation or addition, and test-decrypt the new file before deleting the old one.**

`.env` (`~/estavo-stack/.env`, names only; values by hand or from `ops/stack.sh sync`): `ESTAVO_STACK`, `ESTAVO_BENCH`, `ESTAVO_IMAGE`, `ESTAVO_HOOKS_IMAGE`, `ESTAVO_BIND`, `ESTAVO_HTTP_PORT`, `ESTAVO_HOOKS_PORT`, `ESTAVO_NPM_ADDRESS` (100.67.133.46), `ESTAVO_ADMIN_BIND`, `ESTAVO_ADMIN_PORT`, `ESTAVO_ADMIN_ENFORCE`, `ESTAVO_R2_BUCKET`. Keep a copy of the *values* with the secrets in Apple Passwords.

The admin certificate is self-signed since 25 Dec (`docs/admin-channel.md`, *Renewing it*): it is re-issued, not restored. The Paystack keys are the two files `hooks/paystack-test.env` and `hooks/paystack-live.env` in the table above.

---

## 8. Clean up

On billing-main:
```
shred -u ~/estavo-restore/*.tar
rmdir ~/estavo-restore
```
On the Mac, make sure no `.tar.age` or `.tar` copies are left in Downloads.

Record the restore in the ops log: who, when, which tenant, restore point, reason, and the result.

---

## 9. Restore drills

A backup that has never been restored is only a hope.

| When | Drill |
|---|---|
| Done 24 Dec 2026 | Decrypt test from R2 on the Mac. **Passed:** sha256 matched, archive listed DB, files, private files, site_config |
| **Done 26 Dec 2026** | **Scenario B on demo-estate: passed.** A fresh backup of demo-estate (made the way `ops/backup.py` makes it, without the encryption step because the private key is not on the server; staging data only) was restored with `restore-scratch` into `demo-estate-scratch.estavo.invalid`. Counts matched the live site exactly (Company 1, User 7, Customer 37, Unit 21, Sales Invoice 41, Payment Entry 3, GL Entry 97); the scratch site had its scheduler paused, e-mail muted, no hooks token and no encryption key; `scratch-get` read a record from it; `drop-scratch` removed it, and the plaintext tar was shredded. **It took about an hour** (the restore itself loading 853 tables), on a disk shared with a test run and CI: allow that, and do not start a restore you need quickly on a busy host. **Not drilled live:** the decrypt leg on the Mac for these tars (the 24 Dec R2 test covered that path) |
| **Done 26 Dec 2026** | **Scenario A on demo-estate (in place): passed.** The site was frozen (`ops/tenant.py maintenance demo-estate on`), `ops/backup.py restore` took its own pre-restore copy first (`…-pre-restore.tar.age`, kept, never pruned: delete it by hand when no longer needed), restored the database and files, put back the encryption key, migrated, and left the site frozen. After it: the row counts equalled those before (Company 1, User 7, Customer 37, Unit 21, Sales Invoice 41, Payment Entry 3, GL Entry 97); the encryption key's fingerprint was unchanged, the site's hooks credential and its signed entitlements were still there, all three stored e-mail passwords were still readable, the public ping answered, an Estate President and an Estate Administrator signed in on the public path, `paystack-reconcile` found nothing missing, and `ops/check_stack.sh` passed. A wrong `--confirm-site` was refused. The site was frozen for **53 minutes** (14:52 to 15:45), mostly the database load on a busy shared disk: **plan at least an hour and warn the client** |
| **Done 26 Dec 2026** | **Scenario C, `restore-hooks --replace`, on a throwaway volume: passed.** A decrypted copy of the live ledger was checked (integrity ok; 3 wallet entries, 17 events), then put in place of an older ledger in a throwaway volume with `--floor FLX-2026:7 --floor RCT-2026:3`: the old ledger was kept beside it (`ledger.sqlite.pre-restore-<time>`), the rows were restored, both floors were recorded, and the next numbers issued were `FLX-2026-000008` and `RCT-2026-000004`, above the floors. The live ledger and the live hooks services were not touched, and the volume was removed afterwards. The live path (stopping and starting the hooks services) is covered by unit tests and was not run. |
| Quarterly | Scenario B on one real tenant, plus a check that all three key copies exist |
| Yearly | Scenario C dry run on a spare VM |

---

## 10. Quick reference

```
# Mac: fetch + verify + stream to billing-main
shasum -a 256 <file>.tar.age && cat <file>.tar.age.sha256
./age/age -d -i ~/.estavo/backup-age.key <file>.tar.age \
  | ssh gabriel@10.100.56.12 'umask 077; mkdir -p ~/estavo-restore; cat > ~/estavo-restore/<tenant>-restore.tar'

# billing-main
ops/tenant.py maintenance <tenant> on
ops/backup.py run <tenant> --label pre-restore
ops/backup.py restore <tenant> ~/estavo-restore/<tenant>-restore.tar
ops/tenant.py paystack-reconcile <tenant> --since <restore-point>
ops/tenant.py maintenance <tenant> off
shred -u ~/estavo-restore/*.tar
```
