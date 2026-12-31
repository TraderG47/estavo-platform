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
warn() { echo "  WARN  $*"; }
# One request. The body file is emptied first, so a request that gets no answer never shows the PREVIOUS request's body (that made a connection failure on 30 Dec read
# "Invalid login credentials"). Code 000 is curl's "no HTTP answer at all" (curl exit code in $W/rc): it is retried once after 3 seconds, said out loud on stderr, and if
# it happens again the failure line says "no response (curl exit N)". An HTTP error is never retried.
# Every no-answer is written, with its time, to $RETRY_LOG (default ~/estavo-stack/check-stack-retries.log), together with the last lines of the admin frontend's and the consoles'
# logs for that minute (worker restarts, keepalive and timeout messages): the 30 Dec "-> 000" was never explained, so the evidence is kept the next time it happens.
RETRY_LOG=${CHECK_STACK_RETRY_LOG:-$STACK/check-stack-retries.log}
_log_no_answer() {
	{
		echo "== $(date -u +%FT%TZ) no answer (curl exit $1) from $2"
		if command -v docker >/dev/null 2>&1; then
			for c in estavo-frontend-admin-1 estavo-frontend-1 estavo-backend-console-1 estavo-backend-1; do
				echo "-- $c (last 60 s, up to 15 lines)"
				docker logs --since 60s --tail 15 "$c" 2>&1 | cut -c1-300
			done
		fi
	} >> "$RETRY_LOG" 2>/dev/null || true
}
_http() {
	local code rc
	: > "$W/body"
	code=$("$@" -o "$W/body" -w '%{http_code}'); rc=$?
	if [ "$code" = 000 ]; then
		echo "check_stack: no response (curl exit $rc) from ${*: -1}; trying once more" >&2
		_log_no_answer "$rc" "${*: -1}"
		sleep 3; : > "$W/body"
		code=$("$@" -o "$W/body" -w '%{http_code}'); rc=$?
	fi
	echo "$rc" > "$W/rc"
	echo "$code"
}
req() { _http curl -s -g --max-time 30 -H "Host: $1" "${@:3}" "$BASE$2"; }
# the admin channel (spec 4.3): https://<tenant-id>.admin.flexsource.internal on ESTAVO_ADMIN_BIND:ESTAVO_ADMIN_PORT, TLS unverified here
ENFORCED=${ESTAVO_ADMIN_ENFORCE:-0}
areq() { _http curl -sk -g --max-time 30 -H "Host: $1.admin.flexsource.internal" "${@:3}" "https://$ESTAVO_ADMIN_BIND:${ESTAVO_ADMIN_PORT:-8044}$2"; }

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

	# Desk sessions come from the tenant's own CHECK ACCOUNT (a staging-only user, ops/tenant.py check-account), never from a Master link: a Master link mails
	# alerts@ every time it is used, and a check that sends it several times a day teaches everyone to ignore the one alert that matters. A customer tenant
	# gets no desk session from a check at all: it is read through bench, read-only.
	tenant=$(python3 "$REPO/ops/registry.py" list | awk -F'\t' -v s="$site" '$2 == s {print $1}')
	[ "$ENFORCED" = 1 ] || { ok "the admin channel is not enforced: desk-session checks skipped"; continue; }
	case "$(python3 "$REPO/ops/registry.py" get "$tenant" staging 2>/dev/null)" in 1|True|true) staging=1 ;; *) staging=0 ;; esac
	if [ "$staging" != 1 ]; then
		n=$("$REPO/ops/stack.sh" exec -T backend bench --site "$site" execute frappe.client.get_count --kwargs '{"doctype": "Company"}' 2>/dev/null | tail -1)
		[ "$n" = 1 ] && ok "customer tenant: read through bench, no desk session ($n Company)" || bad "customer tenant: Company count '$n' (read-only check through bench)"
		continue
	fi
	chk="$STACK/secrets/checks/$site.check"
	[ -f "$chk" ] || { bad "no check account for $tenant: ops/tenant.py check-account $tenant"; continue; }
	CHK=estavo-check@estavo.example
	# the check account is an admin-only account: refused on the public path like an unknown user, accepted on the admin channel
	code=$(req "$site" /api/method/login --data-urlencode usr=$CHK --data-urlencode "pwd@$chk" -c "$W/public.jar")
	pubcheck="$code $(cat "$W/body")"
	[ "${pubcheck%% *}" != 200 ] && ! awk '$6 == "sid" && $7 != "Guest" {f = 1} END {exit !f}' "$W/public.jar" 2>/dev/null && ok "the check account is refused on the public path" || bad "the check account on the public path -> $code"
	code=$(areq "$tenant" /api/method/login --data-urlencode usr=$CHK --data-urlencode "pwd@$chk" -c "$jar")
	[ "$code" = 200 ] && grep -q sid "$jar" && ok "the check account opens a session on the admin channel" || { bad "check account sign-in on the admin channel -> $code $([ "$code" = 000 ] && echo "no response (curl exit $(cat "$W/rc"))" || head -c 160 "$W/body")"; continue; }
	req "$site" /api/method/frappe.auth.get_logged_user -b "$jar" >/dev/null
	grep -q "$CHK" "$W/body" && bad "the check account's session works on the public path" || ok "the check account's session is refused on the public path"
	code=$(areq "$tenant" '/api/resource/Company?fields=["name"]' -b "$jar")
	companies=$(python3 -c 'import json,sys; print(",".join(r["name"] for r in json.load(open(sys.argv[1]))["data"]))' "$W/body" 2>/dev/null)
	expected=$(python3 "$REPO/ops/registry.py" get "$tenant" company.name)
	[ "$companies" = "$expected" ] && ok "sees only its own Company ($companies)" || bad "Companies seen: '$companies', expected '$expected'"

	for other in "${SITES[@]}"; do
		[ "$other" = "$site" ] && continue
		areq "${other%%.*}" /api/method/frappe.auth.get_logged_user -b "$jar" >/dev/null
		if grep -q "$CHK" "$W/body"; then bad "$site's session is valid on $other"; else ok "$site's session is refused on $other"; fi
	done
	areq "$tenant" /api/method/logout -b "$jar" >/dev/null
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
		else python3 - "$rep" <<'PY' && ok "every service's record form and every guest page rendered (see the report)" || bad "a record form or a guest page failed (a 500 on a public page fails the deploy) (ops/clickthrough.sh demo-estate.flexsourceltd.com shows which)"
import json, sys
rep = json.load(open(sys.argv[1]))
forms, public = rep.get("forms") or [], rep.get("public") or []
sys.exit(0 if forms and public and all(f.get("ok") for f in forms + public) else 1)
PY
		fi
	fi
fi

# A registry file that is not committed exists only on this disk: a restore of the checkout, or a deploy from a clean one, would lose a client. A warning, not a failure.
DIRTY=$("$REPO/ops/registry_dirty.sh" "$REPO")
if [ -n "$DIRTY" ]; then
	warn "registry file(s) with uncommitted changes: $(echo "$DIRTY" | tr '\n' ' ')- commit them (git add, commit, push to main)"
else
	ok "registry files are committed"
fi

echo
[ "$fails" = 0 ] && echo "ALL CHECKS PASSED (${#SITES[@]} sites)" || { echo "$fails CHECK(S) FAILED"; exit 1; }
