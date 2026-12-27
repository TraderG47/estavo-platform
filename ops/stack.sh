#!/bin/bash
# The only way to run the ESTAVO bench: always compose project `estavo`, runtime directory ~/estavo-stack.
#
#   ops/stack.sh sync         copy compose.yaml + nginx template into ~/estavo-stack, create missing secrets (never
#                             printed), regenerate the site map from the registry
#   ops/stack.sh reload-map   regenerate the site maps and reload nginx in the frontend (and the admin frontend if it runs)
#   ops/stack.sh admin-csr    the admin channel's TLS key (stays here, mode 600) and the command that makes its SELF-SIGNED certificate (there is no
#                             certificate authority any more: each admin machine trusts admin.crt itself, by installing it)
#   ops/stack.sh admin-hosts  hosts-file lines (or the dnsmasq line) for the admin hostnames, from the registry
#   ops/stack.sh admin-up     start the admin frontend (needs the certificate and ESTAVO_ADMIN_BIND, spec 4.3)
#   ops/stack.sh admin-selfsign [remove]   a 2-day self-signed certificate for testing the admin frontend on loopback ONLY (never
#                             overwrites a real certificate; admin-up refuses it on any other address)
#   ops/stack.sh admin-enforce on|off   turn the channel rules on (admin-only accounts and Master links only on the admin channel);
#                             `on` first checks that the admin frontend answers for every active tenant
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
	mkdir -p "$STACK/nginx" "$STACK/generated/tenants" "$STACK/secrets/sites" "$STACK/secrets/hooks/sites" "$STACK/licences" "$STACK/run" "$STACK/secrets/runner"
	chmod 700 "$STACK/run" "$STACK/secrets/runner"   # run/ holds the ops runner's socket, secrets/runner its key (console v2): both mounted into backend-console ONLY; only the ops user, and the container user of the same id, can reach them
	chmod 750 "$STACK"; chmod 700 "$STACK/secrets"; chmod 750 "$STACK/secrets/sites"; chmod 700 "$STACK/secrets/hooks" "$STACK/secrets/hooks/sites"
	# the registry for estavo-hooks (no secrets in it)
	rm -f "$STACK/generated/tenants/"*.yaml
	install -m 644 "$REPO"/ops/tenants/*.yaml "$STACK/generated/tenants/"
	install -m 644 "$REPO/ops/stack/compose.yaml" "$STACK/compose.yaml"
	install -m 644 "$REPO/ops/stack/nginx/frappe.conf.template" "$STACK/nginx/frappe.conf.template"
	install -m 644 "$REPO/ops/stack/nginx/frappe-admin.conf.template" "$STACK/nginx/frappe-admin.conf.template"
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
	for key in ESTAVO_HOOKS_PORT ESTAVO_NPM_ADDRESS ESTAVO_HOOKS_IMAGE ESTAVO_ADMIN_BIND; do  # settings added since the file was created
		grep -q "^$key=" "$STACK/.env" || { echo "$key=" >> "$STACK/.env"; echo "added $key= to $STACK/.env: set it (ESTAVO_HOOKS_PORT: a port free in ss -tlnp)"; }
	done
	grep -q "^ESTAVO_ADMIN_PORT=" "$STACK/.env" || echo "ESTAVO_ADMIN_PORT=8044" >> "$STACK/.env"
	check_admin_bind
	# the admin channel (spec 4.3): its secret, the nginx line that carries it (only the admin frontend mounts it), the TLS folder
	mkdir -p "$STACK/secrets/admin-nginx" "$STACK/secrets/admin-tls"
	chmod 700 "$STACK/secrets/admin-nginx" "$STACK/secrets/admin-tls"
	new_secret "$STACK/secrets/admin-channel"
	(umask 077; printf 'proxy_set_header X-Estavo-Channel "%s";\n' "$(cat "$STACK/secrets/admin-channel")" > "$STACK/secrets/admin-nginx/channel.conf")
	new_secret "$STACK/secrets/db_root_password"
	# MariaDB reads it after dropping to its own user (uid 999), so the file is 644; secrets/ itself is 700, so no other
	# account on this host can reach it.
	chmod 644 "$STACK/secrets/db_root_password"
	python3 "$REPO/ops/registry.py" site-map --bench "$BENCH" --out "$STACK/generated/site-map.conf"
	python3 "$REPO/ops/registry.py" site-map --bench "$BENCH" --admin --out "$STACK/generated/admin-site-map.conf"
}

# The admin frontend listens on ESTAVO_ADMIN_BIND only: never empty, never 0.0.0.0 / ::, and not the public bind's wildcard.
check_admin_bind() {
	local bind
	bind=$(grep '^ESTAVO_ADMIN_BIND=' "$STACK/.env" | head -1 | cut -d= -f2-)
	case "$bind" in
		""|0.0.0.0|"::"|"[::]"|"*") [ -z "$bind" ] || { echo "REFUSED: ESTAVO_ADMIN_BIND=$bind: the admin channel is bound to one address, never a wildcard"; exit 3; } ;;
	esac
}

admin_csr() {
	local dir="$STACK/secrets/admin-tls"
	mkdir -p "$dir"; chmod 700 "$dir"
	[ -f "$dir/admin.key" ] || (umask 077; openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$dir/admin.key")
	echo "the key stays in $dir/admin.key (mode 600, never leaves this host)"
	echo "There is no certificate authority any more: the admin channel uses a SELF-SIGNED certificate (EC P-256, valid 397 days). Make it with:"
	cat <<-'EOF'
		openssl req -x509 -key admin.key -sha256 -days 397 -subj "/O=Flexsource/CN=*.admin.flexsource.internal" -addext "subjectAltName=DNS:*.admin.flexsource.internal" -out admin.crt
	EOF
	echo "(run it inside $dir). Each admin machine must trust admin.crt (install it as a trusted certificate); renew it before it expires by running the same command and ops/stack.sh admin-up again."
	echo "then run: ops/stack.sh admin-up"
}

admin_hosts() {
	local bind
	bind=$(grep '^ESTAVO_ADMIN_BIND=' "$STACK/.env" | head -1 | cut -d= -f2-)
	echo "# one dnsmasq line covers every tenant:  address=/admin.flexsource.internal/${bind:-<ESTAVO_ADMIN_BIND>}"
	echo "# or hosts-file lines on each admin machine:"
	python3 "$REPO/ops/registry.py" list --bench "$BENCH" | awk -v ip="${bind:-<ESTAVO_ADMIN_BIND>}" -F'\t' '$6 == "active" {printf "%s %s.admin.flexsource.internal\n", ip, $1}'
}

admin_selfsign() {
	local dir="$STACK/secrets/admin-tls" bind
	bind=$(grep '^ESTAVO_ADMIN_BIND=' "$STACK/.env" | head -1 | cut -d= -f2-)
	mkdir -p "$dir"; chmod 700 "$dir"
	if [ "${1:-}" = remove ]; then
		[ -f "$dir/admin.crt.selfsigned" ] && rm -f "$dir/admin.crt" "$dir/admin.crt.selfsigned" && echo "the temporary certificate is removed" || echo "no temporary certificate to remove"
		return 0
	fi
	case "$bind" in 127.*|"::1") ;; *) echo "REFUSED: a self-signed certificate is for testing on loopback only (ESTAVO_ADMIN_BIND=${bind:-unset})"; exit 3 ;; esac
	[ -s "$dir/admin.crt" ] && [ ! -f "$dir/admin.crt.selfsigned" ] && { echo "REFUSED: a real certificate is installed; it is never overwritten"; exit 3; }
	[ -f "$dir/admin.key" ] || (umask 077; openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$dir/admin.key")
	openssl req -x509 -key "$dir/admin.key" -sha256 -days 2 -subj "/O=Flexsource/CN=*.admin.flexsource.internal TEMPORARY" \
		-addext "subjectAltName=DNS:*.admin.flexsource.internal" -out "$dir/admin.crt"
	: > "$dir/admin.crt.selfsigned"
	echo "temporary self-signed certificate installed (2 days, loopback only). Remove it with: ops/stack.sh admin-selfsign remove"
}

admin_enforce() {
	local want=${1:-} bind port
	[ "$want" = on ] || [ "$want" = off ] || { echo "usage: ops/stack.sh admin-enforce on|off"; exit 2; }
	bind=$(grep '^ESTAVO_ADMIN_BIND=' "$STACK/.env" | head -1 | cut -d= -f2-)
	port=$(grep '^ESTAVO_ADMIN_PORT=' "$STACK/.env" | head -1 | cut -d= -f2-)
	if [ "$want" = on ]; then
		[ -n "$bind" ] || { echo "ESTAVO_ADMIN_BIND is not set"; exit 3; }
		local fail=0 tid
		for tid in $(python3 "$REPO/ops/registry.py" list --bench "$BENCH" | awk -F'\t' '$6 == "active" {print $1}'); do
			code=$(curl -sk -m 15 -o /dev/null -w '%{http_code}' --resolve "$tid.admin.flexsource.internal:${port:-8044}:$bind" "https://$tid.admin.flexsource.internal:${port:-8044}/api/method/ping" || true)
			[ "$code" = 200 ] && echo "  ok    $tid.admin.flexsource.internal answers on the admin channel" || { echo "  FAIL  $tid.admin.flexsource.internal -> $code"; fail=1; }
		done
		[ $fail -eq 0 ] || { echo "REFUSED: the admin channel does not answer for every tenant; the rules stay off (public Master links keep working)"; exit 3; }
	fi
	local flag=0; [ "$want" = on ] && flag=1
	compose exec -T backend bench set-config -gp estavo_admin_enforce $flag >/dev/null
	# Frappe caches the site config in each worker until it restarts: restart the backends (shared and console) and wait for it (a few seconds)
	compose restart backend backend-console >/dev/null 2>&1
	local up=0 i site
	site=$(python3 "$REPO/ops/registry.py" list --bench "$BENCH" | awk -F'\t' '$6 == "active" {print $2; exit}')
	for i in $(seq 1 40); do
		[ "$(curl -s -m 5 -o /dev/null -w '%{http_code}' -H "Host: $site" "http://${ESTAVO_BIND:-10.100.56.12}:$(grep '^ESTAVO_HTTP_PORT=' "$STACK/.env" | cut -d= -f2-)/api/method/ping")" = 200 ] && { up=1; break; }
		sleep 2
	done
	[ $up = 1 ] || echo "WARNING: the backend did not answer within 80 s of its restart; check ops/stack.sh ps"
	grep -q '^ESTAVO_ADMIN_ENFORCE=' "$STACK/.env" && sed -i "s/^ESTAVO_ADMIN_ENFORCE=.*/ESTAVO_ADMIN_ENFORCE=$flag/" "$STACK/.env" || echo "ESTAVO_ADMIN_ENFORCE=$flag" >> "$STACK/.env"
	echo "admin channel rules: $want (Master links $( [ $flag = 1 ] && echo 'now print admin URLs and work only there' || echo 'print public URLs again' ))"
}

admin_up() {
	check_admin_bind
	grep -q '^ESTAVO_ADMIN_BIND=.\+' "$STACK/.env" || { echo "set ESTAVO_ADMIN_BIND in $STACK/.env first (the admin address on this host)"; exit 3; }
	case "$(grep '^ESTAVO_ADMIN_BIND=' "$STACK/.env" | head -1 | cut -d= -f2-)" in
		127.*|"::1") ;;
		*) [ -f "$STACK/secrets/admin-tls/admin.crt.selfsigned" ] && { echo "REFUSED: the installed certificate is the temporary self-signed one; sign the request from ops/stack.sh admin-csr instead"; exit 3; } ;;
	esac
	[ -s "$STACK/secrets/admin-tls/admin.crt" ] && [ -s "$STACK/secrets/admin-tls/admin.key" ] || { echo "no certificate yet: ops/stack.sh admin-csr, sign it, put admin.crt in $STACK/secrets/admin-tls/"; exit 3; }
	ss -tln | awk '{print $4}' | grep -q ":${ESTAVO_ADMIN_PORT:-8044}$" && ! compose ps --status running frontend-admin 2>/dev/null | grep -q frontend-admin && { echo "port ${ESTAVO_ADMIN_PORT:-8044} is in use by something else"; exit 3; }
	compose --profile admin up -d frontend-admin
}

case "${1:-}" in
	sync) sync ;;
	reload-map)
		python3 "$REPO/ops/registry.py" site-map --bench "$BENCH" --out "$STACK/generated/site-map.conf"
		python3 "$REPO/ops/registry.py" site-map --bench "$BENCH" --admin --out "$STACK/generated/admin-site-map.conf"
		compose exec -T frontend nginx -t -q && compose exec -T frontend nginx -s reload && echo "nginx reloaded"
		if compose ps --status running frontend-admin 2>/dev/null | grep -q frontend-admin; then
			compose exec -T frontend-admin nginx -t -q && compose exec -T frontend-admin nginx -s reload && echo "admin nginx reloaded"
		fi ;;
	admin-csr) admin_csr ;;
	admin-hosts) admin_hosts ;;
	admin-up) admin_up ;;
	admin-enforce) admin_enforce "${2:-}" ;;
	admin-selfsign) admin_selfsign "${2:-}" ;;
	"") echo "usage: ops/stack.sh sync | reload-map | admin-csr | admin-hosts | admin-up | admin-selfsign | admin-enforce on|off | <docker compose args>"; exit 2 ;;
	*)
		for a in "$@"; do
			case "$a" in -v|--volumes|--volumes=*) echo "REFUSED: removing the bench's volumes deletes every tenant's data (needs Gabriel's OK, by hand)"; exit 3;; esac
		done
		compose "$@" ;;
esac
