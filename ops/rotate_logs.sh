#!/usr/bin/env bash
# Rotate the ESTAVO logs (weekly, from cron). Keeps at least 90 days of the ordinary logs and EVERYTHING of the audit log.
#
#   ops/rotate_logs.sh            write the configuration into the stack folder and rotate what is due
#   ops/rotate_logs.sh --dry-run  say what it would do, change nothing
#   ops/rotate_logs.sh --force    rotate everything now
#
# runner.log, check-stack-retries.log, cron.log, renew-paid.log and admin-cert.log: weekly, 14 rotations (98 days), compressed; the running process keeps its file
# (copy then truncate), so a log that a process holds open is never lost. master-actions.jsonl is the audit trail: it is NEVER deleted and never truncated: it is rotated only
# when it grows past 100 MB, by renaming it to a compressed, dated copy (a new file takes its place at once), and every rotated copy is kept for ever.
set -euo pipefail
STACK=${ESTAVO_STACK:-$HOME/estavo-stack}
CONF="$STACK/logrotate.conf"
STATE="$STACK/run/logrotate.state"
mkdir -p "$STACK/run"
cat > "$CONF" <<CFG
$STACK/run/runner.log $STACK/check-stack-retries.log $STACK/backups/cron.log $STACK/backups/renew-paid.log $STACK/backups/admin-cert.log {
    weekly
    rotate 14
    compress
    delaycompress
    missingok
    notifempty
    copytruncate
    dateext
}

$STACK/master-actions.jsonl {
    size 100M
    rotate 100000
    compress
    delaycompress
    missingok
    notifempty
    create 0600
    dateext
    nomail
}
CFG
chmod 600 "$CONF"
case "${1:-}" in
	--dry-run) exec /usr/sbin/logrotate -d -s "$STATE" "$CONF" ;;
	--force) exec /usr/sbin/logrotate -f -s "$STATE" "$CONF" ;;   # rotate now whatever the age or size (a test, or after a log grew wild)
esac
/usr/sbin/logrotate -s "$STATE" "$CONF"
