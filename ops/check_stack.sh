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
# the admin channel (spec 4.3): https://<tenant-id>.admin.flexsource.internal on ESTAVO_ADMIN_BIND:ESTAVO_ADMIN_PORT, TLS unverified here
ENFORCED=${ESTAVO_ADMIN_ENFORCE:-0}
areq() { curl -sk -g --max-time 30 -o "$W/body" -w '%{http_code}' -H "Host: $1.admin.flexsource.internal" "${@:3}" "https://$ESTAVO_ADMIN_BIND:${ESTAVO_ADMIN_PORT:-8044}$2"; }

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
	if [ "$ENFORCED" = 1 ]; then  # the rules are on: the link works only on the admin channel (and is not spent by a public attempt)
		code=$(req "$site" "$path" -c "$W/public.jar")
		# (every visitor gets a cookie sid=Guest; a real session is any other value)
		[ "$code" = 404 ] && ! awk '$6 == "sid" && $7 != "Guest" {f = 1} END {exit !f}' "$W/public.jar" 2>/dev/null && ok "a Master link on the public path is refused" || bad "Master link on the public path -> $code"
		code=$(areq "$tenant" "$path" -c "$jar")
		[ "$code" = 302 ] || [ "$code" = 303 ] || [ "$code" = 200 ] && grep -q sid "$jar" && ok "Master link opens a session on the admin channel" || { bad "admin Master link -> $code $(head -c 160 "$W/body")"; continue; }
		code=$(areq "$tenant" "$path")
		[ "$code" = 404 ] && ok "a used Master link is refused" || bad "Master link reused -> $code"
		code=$(req "$site" /api/method/frappe.auth.get_logged_user -b "$jar")
		grep -q 'master@estavo.example' "$W/body" && bad "the Master session works on the public path" || ok "the Master session is refused on the public path"
		code=$(areq "$tenant" '/api/resource/Company?fields=["name"]' -b "$jar")
	else
		code=$(req "$site" "$path" -c "$jar")
		[ "$code" = 302 ] || [ "$code" = 303 ] || [ "$code" = 200 ] && grep -q sid "$jar" && ok "Master link opens a session" || { bad "Master link -> $code $(head -c 160 "$W/body")"; continue; }
		code=$(req "$site" "$path")
		[ "$code" = 404 ] && ok "a used Master link is refused" || bad "Master link reused -> $code"
		code=$(req "$site" '/api/resource/Company?fields=["name"]' -b "$jar")
	fi
	companies=$(python3 -c 'import json,sys; print(",".join(r["name"] for r in json.load(open(sys.argv[1]))["data"]))' "$W/body" 2>/dev/null)
	expected=$(python3 "$REPO/ops/registry.py" get "$tenant" company.name)
	[ "$companies" = "$expected" ] && ok "sees only its own Company ($companies)" || bad "Companies seen: '$companies', expected '$expected'"

	for other in "${SITES[@]}"; do
		[ "$other" = "$site" ] && continue
		if [ "$ENFORCED" = 1 ]; then areq "${other%%.*}" /api/method/frappe.auth.get_logged_user -b "$jar" >/dev/null; else req "$other" /api/method/frappe.auth.get_logged_user -b "$jar" >/dev/null; fi
		if grep -q 'master@estavo.example' "$W/body"; then bad "$site's session is valid on $other"; else ok "$site's session is refused on $other"; fi
	done
	if [ "$ENFORCED" = 1 ]; then areq "$tenant" /api/method/logout -b "$jar" >/dev/null; else req "$site" /api/method/logout -b "$jar" >/dev/null; fi
done

# the admin channel, when it runs: answers for every tenant, refuses a public name, and a forged header changes nothing on the public path
if [ -n "${ESTAVO_ADMIN_BIND:-}" ] && curl -sk -m 5 -o /dev/null "https://$ESTAVO_ADMIN_BIND:${ESTAVO_ADMIN_PORT:-8044}/" 2>/dev/null; then
	echo "== admin channel (rules enforced: $ENFORCED)"
	for site in "${SITES[@]}"; do
		tid=$(python3 "$REPO/ops/registry.py" list --bench "$ESTAVO_BENCH" | awk -F'\t' -v s="$site" '$2 == s {print $1}')
		code=$(areq "$tid" /api/method/ping)
		[ "$code" = 200 ] && grep -q pong "$W/body" && ok "$tid.admin.flexsource.internal answers" || bad "$tid admin ping -> $code"
		code=$(curl -sk --max-time 10 -o "$W/body" -w '%{http_code}' -H "Host: $site" "https://$ESTAVO_ADMIN_BIND:${ESTAVO_ADMIN_PORT:-8044}/api/method/ping")
		[ "$code" = 404 ] && ok "$site (a public name) is a 404 on the admin frontend" || bad "$site on the admin frontend -> $code"
		code=$(req "$tid.admin.flexsource.internal" /api/method/ping)
		[ "$code" = 404 ] && ok "$tid's admin name is a 404 on the public frontend" || bad "admin name on the public frontend -> $code"
		a=$(req "$site" /api/method/login --data-urlencode usr=Administrator --data-urlencode "pwd@$STACK/secrets/sites/$site.admin" -H "X-Estavo-Channel: forged-by-a-client"; echo " $(cat "$W/body")")
		u=$(req "$site" /api/method/login --data-urlencode usr="nobody-$RANDOM-$tid@unknown.invalid" --data-urlencode pwd=wrong-password-x; echo " $(cat "$W/body")")  # a fresh name each time: Frappe locks a name after a few failures
		[ "${a%% *}" != 200 ] && [ "$a" = "$u" ] && ok "Administrator with a forged channel header on the public path is refused like an unknown user" || bad "forged header: '$a' vs '$u'"
	done
fi

# the console's own container (console v2): it answers on the admin channel, and the shared backend, where every tenant site runs, cannot see the
# ops runner's key or socket (they are mounted in backend-console only)
if [ -n "${ESTAVO_ADMIN_BIND:-}" ] && curl -sk -m 5 -o /dev/null "https://$ESTAVO_ADMIN_BIND:${ESTAVO_ADMIN_PORT:-8044}/" 2>/dev/null; then
	echo "== the console's own container"
	code=$(areq master /api/method/ping)
	[ "$code" = 200 ] && grep -q pong "$W/body" && ok "master.admin.flexsource.internal answers" || bad "console ping -> $code"
	code=$(req master.admin.flexsource.internal /api/method/ping)
	[ "$code" = 404 ] && ok "the console's name is a 404 on the public frontend" || bad "console name on the public frontend -> $code"
	# the console itself, arriving as an operator's browser does (admin frontend -> backend-console), must see the runner's key and answer on its socket
	token=$(python3 "$REPO/ops/runner.py" check-token 2>/dev/null)   # derived from the runner's key; the endpoint answers 404 to anyone without it
	code=$(areq master /api/method/estate_ops.console_runner.reachable -H "X-Estavo-Check: $token")
	[ "$code" = 417 ] && token_note=" (refused: not served by backend-console, or no runner key yet, or a stale runner_check: ops/stack.sh admin-up; ops/runner.py init-key)" || token_note=""
	if [ "$code" = 200 ] && grep -q '"key": *true' "$W/body" && grep -q '"socket": *true' "$W/body"; then ok "the console can reach the ops runner (key and socket, through the admin channel)"
	elif [ "$code" = 200 ] && grep -q '"key": *false' "$W/body"; then bad "the console is served by a backend that cannot see the runner's key: recreate the admin frontend (ops/stack.sh admin-up) so it routes to backend-console"
	elif [ "$code" = 200 ]; then bad "the console sees the key but the ops runner is not answering on its socket (python3 ops/runner.py status; A1)"
	else bad "console reachability check -> $code$token_note"; fi
	"$REPO/ops/stack.sh" ps --status running --services 2>/dev/null | grep -qx backend-console && ok "backend-console is running" || bad "backend-console is not running"
	"$REPO/ops/stack.sh" exec -T backend sh -c 'test ! -e /run/estavo-runner && test ! -e /run/estavo-runner-key && test ! -e /run/estavo-secrets/runner.key' 2>/dev/null \
		&& ok "the shared backend sees neither the runner's key nor its socket" || bad "the shared backend can see the runner's key or socket"
	"$REPO/ops/stack.sh" exec -T backend-console sh -c 'test -d /run/estavo-runner && test -d /run/estavo-runner-key && test ! -e /run/estavo-secrets' 2>/dev/null \
		&& ok "backend-console has the runner's folders and no per-site admin passwords" || bad "backend-console's mounts are not as designed"
fi

# the record forms of every service, opened in a real browser by ops/clickthrough.sh demo-estate.flexsourceltd.com after each deploy (the 18 Dec fault refused every form of a
# switched-on service while the lists still worked). check_stack does not open a browser itself (it would mint a Master link on every run): it reads that run's
# report, and fails if the report is missing, older than the release it follows (the newest file under ops/ or estate_ops/), or has a form that did not open.
if [ -d "$STACK/clickthrough/demo-estate.flexsourceltd.com" ] || [ -n "${ESTAVO_REQUIRE_CLICKTHROUGH:-}" ]; then
	echo "== record forms (the last ops/clickthrough.sh demo-estate.flexsourceltd.com)"
	rep="$STACK/clickthrough/demo-estate.flexsourceltd.com/report.json"
	if [ ! -f "$rep" ]; then bad "no clickthrough report yet: run ops/clickthrough.sh demo-estate.flexsourceltd.com"
	else
		if [ -n "$(find "$REPO/ops" "$REPO/estate_ops" -type f -newer "$rep" -name '*.py' 2>/dev/null | head -1)" ]; then bad "the clickthrough report is older than the code on this host: run ops/clickthrough.sh demo-estate.flexsourceltd.com"
		else python3 - "$rep" <<'PY' && ok "every service's record form opened (see the report)" || bad "a record form did not open (ops/clickthrough.sh demo-estate.flexsourceltd.com shows which)"
import json, sys
forms = json.load(open(sys.argv[1])).get("forms") or []
sys.exit(0 if forms and all(f.get("ok") for f in forms) else 1)
PY
		fi
	fi
fi

echo
[ "$fails" = 0 ] && echo "ALL CHECKS PASSED (${#SITES[@]} sites)" || { echo "$fails CHECK(S) FAILED"; exit 1; }
