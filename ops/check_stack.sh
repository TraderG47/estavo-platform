#!/bin/bash
# Phase 1 checks against the running estavo stack, through the frontend exactly as NPM will reach it.
#
#   ops/check_stack.sh
#
# For every active tenant of this bench (from the registry):
#   * ping answers through its Host; /assets and socket.io work through its Host;
#   * the Administrator can sign in, and sees only this tenant's Company;
#   * that sign-in's session cookie is NOT valid on any other tenant's site (sessions don't cross sites).
# And for the platform:
#   * an unknown Host, the bare IP, and a reserved platform domain all get a plain 404, never a tenant.
# Passwords are read from ~/estavo-stack/secrets by curl itself (--data-urlencode name@file); never printed.
set -uo pipefail

REPO=$(cd "$(dirname "$0")/.." && pwd)
STACK=${ESTAVO_STACK:-$HOME/estavo-stack}
set -a; . "$STACK/.env"; set +a
BASE="http://$ESTAVO_BIND:$ESTAVO_HTTP_PORT"
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
fails=0
ok() { echo "  ok    $*"; }
bad() { echo "  FAIL  $*"; fails=$((fails + 1)); }
req() { curl -s -g --max-time 30 -o "$W/body" -w '%{http_code}' -H "Host: $1" "${@:3}" "$BASE$2"; }

mapfile -t SITES < <(python3 "$REPO/ops/registry.py" list --bench "$ESTAVO_BENCH" | awk -F'\t' '$6 == "active" {print $2}')
[ "${#SITES[@]}" -ge 1 ] || { echo "no active tenants on $ESTAVO_BENCH"; exit 1; }

echo "== unknown hosts get a plain 404"
for host in unknown.example.com "$ESTAVO_BIND" hooks.flexsourceltd.com; do
	code=$(req "$host" /api/method/ping)
	if [ "$code" = 404 ] && ! grep -qi -e pong -e frappe "$W/body"; then ok "$host -> 404"; else bad "$host -> $code $(head -c 120 "$W/body")"; fi
done
code=$(curl -s --max-time 10 -o "$W/body" -w '%{http_code}' "$BASE/api/method/ping")
[ "$code" = 404 ] && ok "no Host header -> 404" || bad "no Host header -> $code"

for site in "${SITES[@]}"; do
	echo "== $site"
	code=$(req "$site" /api/method/ping)
	[ "$code" = 200 ] && grep -q '"pong"' "$W/body" && ok "ping" || bad "ping -> $code $(head -c 120 "$W/body")"
	code=$(req "$site" /assets/estate_ops/estate_ops/manifest.json)
	[ "$code" = 200 ] && ok "/assets" || bad "/assets -> $code"
	code=$(req "$site" "/socket.io/?EIO=4&transport=polling")
	[ "$code" = 200 ] && grep -q '"sid"' "$W/body" && ok "socket.io handshake" || bad "socket.io -> $code $(head -c 120 "$W/body")"

	jar="$W/$site.cookies"
	# Administrator never signs in over HTTP, and is refused exactly like an unknown user (spec section 10).
	code=$(req "$site" /api/method/login --data-urlencode usr=Administrator --data-urlencode "pwd@$STACK/secrets/sites/$site.admin")
	admin="$code $(cat "$W/body")"
	code=$(req "$site" /api/method/login --data-urlencode usr=nobody@unknown.invalid --data-urlencode pwd=wrong-password-x)
	unknown="$code $(cat "$W/body")"
	[ "${admin%% *}" != 200 ] && [ "$admin" = "$unknown" ] && ok "Administrator refused like an unknown user" || bad "Administrator login: '$admin' vs unknown '$unknown'"

	# The Master enters through a one-time signed link (ops/master.py), never the login page.
	tenant=$(python3 "$REPO/ops/registry.py" list | awk -F'\t' -v s="$site" '$2 == s {print $1}')
	url=$(python3 "$REPO/ops/master.py" open "$tenant" --reason "check_stack.sh" 2>/dev/null)
	path="/${url#https://*/}"
	code=$(req "$site" "$path" -c "$jar")
	[ "$code" = 302 ] || [ "$code" = 303 ] || [ "$code" = 200 ] && grep -q sid "$jar" && ok "Master link opens a session" || { bad "Master link -> $code $(head -c 160 "$W/body")"; continue; }
	code=$(req "$site" "$path")
	[ "$code" = 404 ] && ok "a used Master link is refused" || bad "Master link reused -> $code"
	code=$(req "$site" '/api/resource/Company?fields=["name"]' -b "$jar")
	companies=$(python3 -c 'import json,sys; print(",".join(r["name"] for r in json.load(open(sys.argv[1]))["data"]))' "$W/body" 2>/dev/null)
	expected=$(python3 "$REPO/ops/registry.py" get "$tenant" company.name)
	[ "$companies" = "$expected" ] && ok "sees only its own Company ($companies)" || bad "Companies seen: '$companies', expected '$expected'"

	for other in "${SITES[@]}"; do
		[ "$other" = "$site" ] && continue
		req "$other" /api/method/frappe.auth.get_logged_user -b "$jar" >/dev/null
		if grep -q 'master@estavo.example' "$W/body"; then bad "$site's session is valid on $other"; else ok "$site's session is refused on $other"; fi
	done
	req "$site" /api/method/logout -b "$jar" >/dev/null
done

echo
[ "$fails" = 0 ] && echo "ALL CHECKS PASSED (${#SITES[@]} sites)" || { echo "$fails CHECK(S) FAILED"; exit 1; }
