#!/bin/bash
# A release, site by site (spec section 11): for each active tenant of this bench, in registry order:
#   maintenance mode on -> pre-migrate backup (ops/backup.py run, kept locally and uploaded) -> bench migrate
#   -> smoke check through the frontend (ping through the site's Host) -> maintenance mode off -> next site.
# The first failure stops the rollout: that site stays in maintenance mode, and its pre-migrate backup is the rollback
# point. Sites already migrated stay on the new release.
#
#   ops/migrate_all.sh [tenant...]        (default: every active tenant of this bench)
set -euo pipefail

REPO=$(cd "$(dirname "$0")/.." && pwd)
STACK=${ESTAVO_STACK:-$HOME/estavo-stack}
set -a; . "$STACK/.env"; set +a
BASE="http://$ESTAVO_BIND:$ESTAVO_HTTP_PORT"
S="$REPO/ops/stack.sh"

if [ $# -gt 0 ]; then TENANTS=("$@"); else
	mapfile -t TENANTS < <(python3 "$REPO/ops/registry.py" list --bench "$ESTAVO_BENCH" | awk -F'\t' '$6 == "active" {print $1}')
fi
site_of() { python3 "$REPO/ops/registry.py" list | awk -F'\t' -v t="$1" '$1 == t {print $2}'; }

for t in "${TENANTS[@]}"; do
	site=$(site_of "$t")
	[ -n "$site" ] || { echo "unknown tenant $t"; exit 1; }
	echo "== $t ($site)"
	"$S" exec -T backend bench --site "$site" set-maintenance-mode on
	echo "   backup"
	if ! "$REPO/ops/backup.py" run "$t"; then echo "STOPPED: pre-migrate backup of $t failed; $site is in maintenance mode"; exit 1; fi
	echo "   migrate"
	if ! "$S" exec -T backend bench --site "$site" migrate; then
		echo "STOPPED: migrate failed on $site. It stays in maintenance mode; the backup above is the rollback point."; exit 1
	fi
	"$S" exec -T backend bench --site "$site" set-maintenance-mode off
	got=$(curl -s --max-time 30 -H "Host: $site" "$BASE/api/method/ping" || true)
	if [ "$got" != '{"message":"pong"}' ]; then
		"$S" exec -T backend bench --site "$site" set-maintenance-mode on
		echo "STOPPED: smoke check failed on $site (ping: ${got:-nothing}); back in maintenance mode"; exit 1
	fi
	echo "   ok"
done
echo "all ${#TENANTS[@]} sites migrated"
