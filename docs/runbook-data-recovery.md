# ESTAVO — Data Recovery Runbook

**Owner:** Gabriel Adeyemo (Flexsource Solutions Limited)
**Status:** v1, 24 Dec 2026. Steps marked **[CC]** are for Claude Code to confirm or build and then mark as verified.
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

1. **Freeze the tenant.** Put the site in maintenance mode so nobody enters data during the restore:
   **[CC]** `ops/tenant.py maintenance <tenant> on`
2. **Snapshot what's there now**, even if it's broken. It may hold entries made after the backup:
   **[CC]** `ops/backup.py run <tenant> --label pre-restore`
3. **Restore:**
   **[CC] build if missing:** `ops/backup.py restore <tenant> ~/estavo-restore/<tenant>-restore.tar`
   It should:
   - unpack inside the backend container;
   - run `bench --site <site> restore <database.sql.gz> --with-public-files <files.tgz> --with-private-files <private-files.tgz>`;
   - put back `encryption_key` from `site_config_backup.json`. **Without the matching key, every stored password and API secret on the site is unreadable;**
   - run `bench --site <site> migrate`;
   - refuse to run unless the tenant is in maintenance mode, and ask for the site name to be typed to confirm.
4. **Check:** log in through the admin channel. Then check the latest invoice and receipt dates, a few resident records, and that the licence status reads correctly.
5. **Reconcile payments** (section 6).
6. **Unfreeze:** **[CC]** `ops/tenant.py maintenance <tenant> off`
7. **Tell the client** it's done, and which date the data is back to.

### Scenario B — recover one record without rolling back the site

1. **[CC]** `ops/backup.py restore-scratch <tenant> ~/estavo-restore/<tenant>-restore.tar`
   This restores into a temporary site, `<tenant>-scratch`, reachable only through the admin channel. It sends no mail, no WhatsApp and no Paystack calls, and runs no scheduler.
2. Find the record in the scratch site, export it (Data Export or JSON), and import it into the live site.
3. **[CC]** `ops/backup.py drop-scratch <tenant>`

### Scenario C — billing-main is lost

1. Rebuild the host: Docker, Tailscale, the 10.100.56.12 address, firewall.
2. `git clone` estavo-platform, then bring up the stack per the repo's install guide **[CC]: link it here**.
3. Re-create `~/estavo-stack/secrets/` from Apple Passwords (section 7).
4. Restore **estavo-hooks first**: licences, ledger and routing depend on it. **[CC]** `ops/backup.py restore-hooks <file>`
5. Restore the console, then each tenant (Scenario A, steps 3–4, for each). Freezing is unnecessary on a fresh host.
6. NPM on the webcontrol VPS needs no change if the host keeps the same IP and ports.
7. Re-install the cron jobs from `~/estavo-cron`: backup, renew-paid.
8. Run one backup immediately and confirm that it reaches R2.

---

## 6. After a restore: payments and money

Paystack has its own record of every payment, so nothing paid is ever lost. Payments made after the restore point may be missing from ESTAVO, though.

- **[CC]** `ops/tenant.py paystack-reconcile <tenant> --since <restore-point>`
  Lists Paystack transactions newer than the restore point that ESTAVO doesn't have, and re-applies them. Re-applying must be safe to repeat: a payment already recorded is skipped.
- **Licence credit:** if estavo-hooks was restored, run the same reconciliation for top-ups and sweeps. Check that `ops/tenant.py wallet <tenant>` agrees with the latest statement.
- **Invoice numbers** (`FLX-`, `RCT-`) must never be reused. If a restore rolls the counter back, **[CC]** the restore must move it forward past the highest number Paystack or the e-mail log shows was issued.

---

## 7. Secrets to re-create by hand (Scenario C)

Keep each one in Apple Passwords. Re-create each file in your own SSH session with `umask 077`, `nano`, then `chmod 600`. Never paste them into chat or Claude Code.

Files under `~/estavo-stack/secrets/` (the directory is mode 700; each file 600 unless noted):

| File | Contents / how to re-create |
|---|---|
| `sites/smtp.env` | smtp.gmail.com:587, the estavo@ app password, From addresses (by hand) |
| `rclone.conf` | remote `r2`: R2 access key, secret, endpoint (by hand) |
| `hooks/paystack-test.env`, `hooks/paystack-live.env` | one line each, `PAYSTACK_SECRET_KEY=…`. Re-create with `ops/tenant.py paystack-key test` / `live` (prompts, never echoed). Test and live are separate files |
| `hooks/sites/<site>.token` and `sites/<site>.hooks-token` | per-site token pair between a site and hooks. Generated by the tooling, not typed; **[CC] to confirm** the re-issue command when `restore-hooks` is built |
| `admin-tls/admin.crt`, `admin-tls/admin.key` | re-issue: `ops/stack.sh admin-csr`, sign on the Mac's CA, put `admin.crt` back |
| `admin-channel`, `admin-nginx/channel.conf`, `db_root_password`, `sites/<site>.admin` | generated by `ops/stack.sh sync` / provisioning; on a new host they are new values (restored databases carry their own users) |

**Outside `secrets/`, and not backed up by anything yet:**

| Path | Contents |
|---|---|
| `~/.config/estavo/licence/<kid>.key` | Ed25519 licence signing key (PEM, mode 600, only `ops/license.py` opens it). The public half is in `estate_ops/licensing/keys.py`, so existing licences keep verifying. **If the key is lost no licence can be renewed or issued; every client would need a new key and a re-signed licence.** Proposal below |
| `~/.config/estavo/master/` | the Master link signing keys (`ops/master.py`). Losing them only means re-keying: operators get new links |

**Offline copy (done 25 Dec):** `ops/license.py backup-keys > estavo-keys-<date>.tar.age` packs the licence and Master key files and encrypts them with age to the backup recipient, writing to stdout only (it refuses a terminal), so the keys never appear in plain form on disk or in output. The file was copied to the Mac vault (`~/.estavo/key-backups/`), test-decrypted there (it lists `licence/estavo-2026-1.key` and `master/master-2026-1.key`, and the hashes matched the live keys), and the server copy was deleted. It decrypts only with `backup-age.key`, so there is no new secret to guard. **Re-run `backup-keys` after any key rotation or addition, and test-decrypt the new file before deleting the old one.**

`.env` (`~/estavo-stack/.env`, names only; values by hand or from `ops/stack.sh sync`): `ESTAVO_STACK`, `ESTAVO_BENCH`, `ESTAVO_IMAGE`, `ESTAVO_HOOKS_IMAGE`, `ESTAVO_BIND`, `ESTAVO_HTTP_PORT`, `ESTAVO_HOOKS_PORT`, `ESTAVO_NPM_ADDRESS` (100.67.133.46), `ESTAVO_ADMIN_BIND`, `ESTAVO_ADMIN_PORT`, `ESTAVO_ADMIN_ENFORCE`, `ESTAVO_R2_BUCKET`. Keep a copy of the *values* with the secrets in Apple Passwords.

---|---|
| `secrets/sites/smtp.env` | smtp.gmail.com, estavo@ app password, from-addresses |
| `secrets/rclone.conf` | R2 access key, secret, endpoint (ESTAVO account) |
| Paystack keys (test and live) | **[CC]** list the exact file names |
| `secrets/admin-tls/` | Re-issue: new CSR, signed by the CA on the Mac |
| Licence signing key | Lives in `~/.config/estavo/licence/<kid>.key` (only `ops/license.py` opens it). Backed up offline, encrypted to the backup age key (`ops/license.py backup-keys`, section above); restore by decrypting that file on the Mac and putting the key back, mode 600. Losing it with no backup means no licence can be renewed or issued |
| `.env` values | `ESTAVO_NPM_ADDRESS=100.67.133.46`, `ESTAVO_ADMIN_BIND`, `ESTAVO_R2_BUCKET`, and the rest **[CC] list them** |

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
| **[CC]** before go-live | Full Scenario B on demo-estate: restore to scratch, open it, drop it. **Waiting:** needs `restore-scratch` / `drop-scratch` (not built yet; proposal reported 24 Dec) |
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
