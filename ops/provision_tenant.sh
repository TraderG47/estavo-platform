#!/bin/bash
# Provision (or re-check) one tenant's site on this bench, from its registry file. Idempotent: run it again at any
# time; every step checks first and only does what is missing. It never deletes or overwrites a site.
#
#   ops/provision_tenant.sh <tenant id> [--migrate]
#
# Steps: validate the registry -> refuse a tenant of another bench -> bench new-site <site_name> with erpnext + the
# ESTAVO app (only if the site doesn't exist) -> Company and Estate Settings from the registry (ERPNext's setup wizard,
# headless) -> host_name and maintenance mode from the registry -> regenerate the domain map and reload nginx ->
# smoke check through the frontend -> print the webhook URLs to register.
# Secrets are files under ~/estavo-stack/secrets (mode 600), read inside the container, never printed or logged.
set -euo pipefail

TENANT=${1:?usage: ops/provision_tenant.sh <tenant id> [--migrate]}
MIGRATE=${2:-}
REPO=$(cd "$(dirname "$0")/.." && pwd)
STACK=${ESTAVO_STACK:-$HOME/estavo-stack}
[ -f "$STACK/.env" ] || { echo "no $STACK/.env: run ops/stack.sh sync first"; exit 1; }
set -a; . "$STACK/.env"; set +a
REG="python3 $REPO/ops/registry.py"
STACK_SH="$REPO/ops/stack.sh"
say() { printf '\n== %s\n' "$*"; }

say "registry"
$REG validate
get() { $REG get "$TENANT" "$1"; }
SITE=$(get site_name)
BENCH=$(get bench)
STATUS=$(get status)
[ "$BENCH" = "$ESTAVO_BENCH" ] || { echo "REFUSED: $TENANT lives on bench '$BENCH', this is '$ESTAVO_BENCH'"; exit 1; }
echo "$TENANT -> $SITE ($(get tenant_type), short code $(get short_code), status $STATUS)"

say "stack"
"$STACK_SH" ps --status running --services | grep -qx backend || { echo "the backend is not running: ops/stack.sh up -d"; exit 1; }
bexec() { "$STACK_SH" exec -T backend "$@"; }

say "admin password (file only, never shown)"
PW="$STACK/secrets/sites/$SITE.admin"
if [ ! -s "$PW" ]; then
	(umask 077; openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | head -c 32 > "$PW")
	echo "created $PW"
else
	echo "exists: $PW"
fi

say "site"
if bexec test -f "sites/$SITE/site_config.json"; then
	echo "site $SITE exists: not recreated"
else
	# Secrets are read inside the container from mounted files; the site name was validated by the registry.
	bexec bash -c 'set -e; site=$1
		bench new-site "$site" \
			--mariadb-user-host-login-scope=% \
			--db-root-username root --db-root-password "$(cat /run/secrets/db_root_password)" \
			--admin-password "$(cat "/run/estavo-secrets/$site.admin")" \
			--install-app erpnext --install-app estate_ops' _ "$SITE"
fi
APPS=$(bexec bench --site "$SITE" list-apps 2>/dev/null || true)
for app in erpnext estate_ops; do
	if ! grep -q "^$app" <<<"$APPS"; then
		echo "installing $app"
		bexec bench --site "$SITE" install-app "$app"
	fi
done
bexec bench --site "$SITE" list-apps

if [ "$MIGRATE" = "--migrate" ]; then
	say "migrate"
	bexec bench --site "$SITE" migrate
fi

say "company and Estate Settings"
CFG=$(python3 - "$REPO" "$TENANT" <<'PY'
import json, sys
sys.path.insert(0, sys.argv[1] + "/ops")
import registry
t = registry.load()[sys.argv[2]]
print(json.dumps({"site": t["site_name"], "company": t["company"]["name"], "abbr": t["short_code"],
	"country": t["company"]["country"], "currency": t["company"]["currency"], "time_zone": t["company"]["time_zone"],
	"tenant_type": t["tenant_type"], "short_code": t["short_code"], "tenant_id": t["id"],
	"staging": bool(t["staging"]), "whatsapp": {k: t["whatsapp"].get(k) for k in ("phone_number_id", "waba_id", "waba")}}))
PY
)
bexec bash -c 'cd sites && ../env/bin/python - "$@"' _ "$SITE" "$CFG" < "$REPO/ops/provision/setup_tenant.py"

say "site settings"
bexec bench --site "$SITE" set-config host_name "https://$SITE"
if [ "$STATUS" = "suspended" ]; then
	bexec bench --site "$SITE" set-maintenance-mode on
else
	bexec bench --site "$SITE" set-maintenance-mode off
fi

say "licence"
if [ "$STATUS" != "suspended" ]; then
	"$REPO/ops/license.py" ensure "$TENANT"  # a staging tenant gets a demo; any other tenant needs one issued first
	say "entitlements"
	"$REPO/ops/features.py" ensure "$TENANT"  # a staging tenant gets its base set; any other tenant is granted explicitly
fi

if [ "$STATUS" != "suspended" ] && grep -q '"staging": true' <<<"$CFG"; then
	say "demo data (staging only, made-up people, once)"
	bexec bench --site "$SITE" execute estate_ops.demo_seed.seed
fi

say "single sign-on (spec 4.4): the site's client on the console; the site's Master account has no password, SSO is the only way in"
python3 "$REPO/ops/console.py" register-client "$TENANT" --if-console

say "routing"
"$STACK_SH" reload-map

say "smoke check through the frontend (Host: $SITE)"
got=$(curl -s --max-time 30 -H "Host: $SITE" "http://$ESTAVO_BIND:$ESTAVO_HTTP_PORT/api/method/ping" || true)
if [ "$STATUS" = "suspended" ]; then
	echo "suspended: ping answered ${got:-nothing} (maintenance mode)"
else
	[ "$got" = '{"message":"pong"}' ] || { echo "SMOKE CHECK FAILED: ping returned ${got:-nothing}"; exit 1; }
	echo "ping: pong"
fi

say "done: $TENANT"
cat <<EOF
Payments and WhatsApp webhooks reach this site only through estavo-hooks (hooks.flexsourceltd.com): nothing to register
per site. Paystack routes by the prefix $($REG get "$TENANT" short_code)- (phase 3); WhatsApp by the tenant's number (phase 2).
Not done here (later phases): first Estate Administrator (1b), backups to R2 (6), seed data (7).
The site's encryption_key is in sites/$SITE/site_config.json (volume estavo_sites): record it off-server.
The Administrator password is in $PW.
EOF
