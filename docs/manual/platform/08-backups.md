# A8 · Backups

Applies to: main @ fb6ad5c, 26 Dec 2026  ·  Status: DRAFT for review (batch 3)

## The nightly job and what it includes (sites, console, hooks ledger)
_Status: **Live**_

At **01:30** every night cron runs `ops/backup.py run --all` from `~/estavo-cron` (a fixed checkout of `main`, so a half-finished branch never affects it; update it after each deploy: `git -C ~/estavo-cron fetch -q origin && git -C ~/estavo-cron checkout -q --detach origin/main`). It backs up, one after another:

- every **active tenant site** of this bench: `bench backup --with-files --compress` (database, public and private files, `site_config.json`);
- the **console site** (named `console`; it is served by its own container, `backend-console`, but it is backed up and restored exactly like a tenant, through the shared backend, because both share the sites volume and the database; after restoring it, restart `backend-console` with `ops/stack.sh restart backend-console`);
- the **hooks ledger** (named `hooks`): the payments and licence-credit ledger, copied with SQLite's online backup, integrity-checked, then encrypted. **This is the most valuable file on the server: it is the financial record.**

Each backup is streamed out of the container as one tar and **encrypted with age to Flexsource's public key** (`ops/platform.yaml`, `backup.age_recipients`). It is kept as `~/estavo-stack/backups/<name>/<site>-<stamp>.tar.age` with its SHA-256 beside it, and the last **14** local copies are kept (`--keep N` changes it). **The private key is never on the server**, so the server can write backups but cannot read them. Output goes to `~/estavo-stack/backups/cron.log` and one line per run to `backup-log.jsonl`.

Commands (A12 has every option):
```
ops/backup.py run demo-estate            # one tenant now; also: console, hooks, or --all
ops/backup.py list <tenant>              # the local copies, newest first
ops/backup.py verify <tenant> [file]     # SHA-256 and the age header, on the server
```
**What you should see** after a run: `<name>: <bytes> in <s>, uploaded: True, pruned N`. **If it goes wrong:** `uploaded: False` means R2 was unreachable or not configured (below); a failed integrity check on the ledger is a stop-and-look, not something to retry past. **You are e-mailed:** when a night's run has a backup that **failed** or was made but **not uploaded**, an e-mail from `alerts@` names it (subject "ESTAVO nightly backup needs attention"); the same lines are in `cron.log` (A9).

## R2 and retention
_Status: **Live**_

When `~/estavo-stack/secrets/rclone.conf` exists and `~/estavo-stack/.env` names `ESTAVO_R2_BUCKET`, each file and its `.sha256` is also copied to **Cloudflare R2** under the tenant's own prefix (`<tenant>/`, the console under `console/`, the ledger under `hooks/`). Local copies beyond the newest 14 are pruned by the job; **R2 copies are not pruned by it**: they follow the bucket's own lifecycle rule in Cloudflare. **The rule Gabriel will set (to be created in Cloudflare; it is not set yet):** the tenant prefixes and `console/` keep **90 days**; the `hooks/` prefix, which holds the financial ledger, keeps **at least 7 years**. Labelled copies made before a restore are never pruned locally. The R2 access key and endpoint live only in `rclone.conf` (mode 600, never printed).

## The age key and its three copies; the test-decrypt
_Status: **Live**_

The **private** age key (`backup-age.key`) is what decrypts every backup. It is **not on billing-main** (removed 25 Dec). Keep it in three places you control (Apple Passwords, the Mac and one more), and never together with the backup files. Test it, on the Mac, after any change and every quarter:

```
ssh gabriel@10.100.56.12 'cat ~/estavo-stack/backups/<tenant>/<file>.tar.age' | age -d -i ~/.estavo/backup-age.key | tar -t | head
```
**Quote the remote command** as shown: unquoted, your Mac expands `~` to its own home folder and the command fails. If your `~/.ssh/config` has a Host alias for the server (for example `billing-main`), you can use the alias in place of `gabriel@10.100.56.12`. It should list the database dump, the files and `site_config.json`. For a full restore test (load the database into a throwaway MariaDB and compare row counts with the live site), pipe the decrypted tar into `ops/backup.py verify <tenant> <file>.tar.age --decrypted -` on the server (the example is in `ops/backup.py --help` and A12). The same check applies to the newest `hooks/ledger-*.tar.age`.

The licence signing key and the Master link keys have their own encrypted backup (`ops/license.py backup-keys`, A3 and A11); it decrypts with the same age key.

## Restores: see `docs/runbook-data-recovery.md`
_Status: **Live** for the backups; the restore commands are **Built** (26 Dec) and the Scenario B drill is recorded in the runbook, section 9_

The recovery scenarios, the order of steps, the secrets to re-create by hand and the drill record are in `docs/runbook-data-recovery.md`. The commands (A12 has every option), all working from a **decrypted** tar made on the Mac with the private age key, which is never on billing-main:

```
ops/tenant.py maintenance <tenant> on|off                                        # freeze a site for a restore
ops/backup.py restore <tenant> <restore.tar> --confirm-site <site>               # Scenario A: replace a frozen tenant (takes a pre-restore copy first)
ops/backup.py restore-scratch <tenant> <restore.tar>                             # Scenario B: the backup in a throwaway site that sends nothing
ops/backup.py scratch-get <tenant> <DocType> [--name N]  |  drop-scratch <tenant>
ops/backup.py restore-hooks <ledger.tar> [--replace --confirm-host billing-main --floor FLX-2027:N --reason "…"]   # Scenario C, the ledger
ops/tenant.py paystack-reconcile <tenant> --since <date> [--apply]               # payments Paystack has and the ledger lacks
```
**Rehearsals (26 Dec), all passed and recorded in the runbook:** Scenario B (a backup read in a throwaway site, 1 hour on the shared disk), Scenario A on demo-estate in place (the site was frozen for 53 minutes, so allow at least an hour; counts, the encryption key's fingerprint, the hooks credential and entitlements all unchanged), and `restore-hooks --replace` on a throwaway volume (the old ledger kept, the number floors recorded, the next numbers continuing). The one path **not** rehearsed on the live ledger is `restore-hooks --replace` stopping and starting the live hooks services; it is unit-tested only. Do not improvise a restore on a live tenant: follow the runbook's order.
