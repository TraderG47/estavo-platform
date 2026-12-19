#!/bin/bash
# The only way to run the ESTAVO bench: always compose project `estavo`, runtime directory ~/estavo-stack.
#
#   ops/stack.sh sync         copy compose.yaml + nginx template into ~/estavo-stack, create missing secrets (never
#                             printed), regenerate the site map from the registry
#   ops/stack.sh reload-map   regenerate the site map and reload nginx in the frontend (no restart)
#   ops/stack.sh <compose args...>   e.g. up -d, ps, logs -f frontend, exec backend bench --site X ...
#
# Refuses `down -v` / `--volumes` and `rm -v`: removing the bench's volumes deletes every tenant's data and needs
# Gabriel's explicit OK, done by hand.
set -euo pipefail

REPO=$(cd "$(dirname "$0")/.." && pwd)
STACK=${ESTAVO_STACK:-$HOME/estavo-stack}
BENCH=${ESTAVO_BENCH:-billing-main}
compose() { docker compose -p estavo --project-directory "$STACK" -f "$STACK/compose.yaml" "$@"; }

new_secret() {  # file: 40 random characters, created once, mode 600, never shown
	[ -s "$1" ] && return 0
	(umask 077; openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | head -c 40 > "$1")
	[ "$(wc -c < "$1")" -eq 40 ] || { echo "could not create $1"; exit 1; }
}

sync() {
	mkdir -p "$STACK/nginx" "$STACK/generated/tenants" "$STACK/secrets/sites" "$STACK/secrets/hooks/sites" "$STACK/licences"
	chmod 750 "$STACK"; chmod 700 "$STACK/secrets"; chmod 750 "$STACK/secrets/sites"; chmod 700 "$STACK/secrets/hooks" "$STACK/secrets/hooks/sites"
	# the registry for estavo-hooks (no secrets in it)
	rm -f "$STACK/generated/tenants/"*.yaml
	install -m 644 "$REPO"/ops/tenants/*.yaml "$STACK/generated/tenants/"
	install -m 644 "$REPO/ops/stack/compose.yaml" "$STACK/compose.yaml"
	install -m 644 "$REPO/ops/stack/nginx/frappe.conf.template" "$STACK/nginx/frappe.conf.template"
	if [ ! -f "$STACK/.env" ]; then
		umask 077
		cat > "$STACK/.env" <<-EOF
		# ESTAVO bench runtime settings (no secrets here: they are files under secrets/).
		ESTAVO_STACK=$STACK
		ESTAVO_BENCH=$BENCH
		ESTAVO_IMAGE=estavo-platform:dev
		ESTAVO_BIND=10.100.56.12
		ESTAVO_HTTP_PORT=
		ESTAVO_HOOKS_PORT=
		ESTAVO_NPM_ADDRESS=
		EOF
		echo "created $STACK/.env: set ESTAVO_HTTP_PORT (a port free in ss -tlnp and not forwarded by NPM)"
	fi
	for key in ESTAVO_HOOKS_PORT ESTAVO_NPM_ADDRESS ESTAVO_HOOKS_IMAGE; do  # settings added since the file was created
		grep -q "^$key=" "$STACK/.env" || { echo "$key=" >> "$STACK/.env"; echo "added $key= to $STACK/.env: set it (ESTAVO_HOOKS_PORT: a port free in ss -tlnp)"; }
	done
	new_secret "$STACK/secrets/db_root_password"
	# MariaDB reads it after dropping to its own user (uid 999), so the file is 644; secrets/ itself is 700, so no other
	# account on this host can reach it.
	chmod 644 "$STACK/secrets/db_root_password"
	python3 "$REPO/ops/registry.py" site-map --bench "$BENCH" --out "$STACK/generated/site-map.conf"
}

case "${1:-}" in
	sync) sync ;;
	reload-map)
		python3 "$REPO/ops/registry.py" site-map --bench "$BENCH" --out "$STACK/generated/site-map.conf"
		compose exec -T frontend nginx -t -q && compose exec -T frontend nginx -s reload && echo "nginx reloaded" ;;
	"") echo "usage: ops/stack.sh sync | reload-map | <docker compose args>"; exit 2 ;;
	*)
		for a in "$@"; do
			case "$a" in -v|--volumes|--volumes=*) echo "REFUSED: removing the bench's volumes deletes every tenant's data (needs Gabriel's OK, by hand)"; exit 3;; esac
		done
		compose "$@" ;;
esac
