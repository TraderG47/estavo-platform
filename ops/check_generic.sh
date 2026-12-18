#!/bin/bash
# Phase 4 acceptance (spec section 7): a site shows nothing of the estate the code was forked from.
#
#   ops/check_generic.sh [site...]        (default: every active tenant of this bench)
#
# Through each site's own Host, as NPM reaches it: the rendered sign-in, password-reset, portal and guest pages
# (pay link, issue link, notice link, gate, a missing page) and EVERY file under /assets; then the site's settings and
# configuration records (estate_ops.branding.scan_site). Fails on "Kingsbay", "KBE" or "Willcrown", any case.
set -uo pipefail

REPO=$(cd "$(dirname "$0")/.." && pwd)
STACK=${ESTAVO_STACK:-$HOME/estavo-stack}
set -a; . "$STACK/.env"; set +a
BASE="http://$ESTAVO_BIND:$ESTAVO_HTTP_PORT"
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
WORDS='kingsbay|willcrown|\bkbe\b'
fails=0
ok() { echo "  ok    $*"; }
bad() { echo "  FAIL  $*"; fails=$((fails + 1)); }

if [ $# -gt 0 ]; then SITES=("$@"); else
	mapfile -t SITES < <(python3 "$REPO/ops/registry.py" list --bench "$ESTAVO_BENCH" | awk -F'\t' '$6 == "active" {print $2}')
fi
[ "${#SITES[@]}" -ge 1 ] || { echo "no sites"; exit 1; }

# every file under /assets, as the bench serves it (the same for every site)
"$REPO/ops/stack.sh" exec -T backend bash -c 'cd sites/assets && find -L . -type f ! -name "*.gz" ! -name "*.br" | sed "s|^\./||"' > "$W/assets" 2>/dev/null
echo "== $(wc -l < "$W/assets") files under /assets"

PAGES=(/login "/login?redirect-to=/my-estate" "/update-password?key=not-a-key" /my-estate /gate /p/not-a-token /i/not-a-token /n/not-a-token
	/no-such-page "/api/method/estate_ops.branding.manifest?app=portal" "/api/method/estate_ops.branding.manifest?app=gate")

for site in "${SITES[@]}"; do
	echo "== $site"
	n=0
	for path in "${PAGES[@]}"; do
		code=$(curl -s -g -L --max-time 30 -o "$W/body" -w '%{http_code}' -H "Host: $site" "$BASE$path")
		n=$((n + 1))
		if grep -Eiq "$WORDS" "$W/body"; then bad "$path ($code): $(grep -Eio "$WORDS" "$W/body" | sort -u | tr '\n' ' ')"; fi
	done
	ok "$n pages rendered and checked"
	# assets, eight at a time; prints the path of any file that has one of the words
	export BASE site WORDS
	xargs -a "$W/assets" -P 8 -I{} bash -c 'curl -s --max-time 30 -H "Host: $site" "$BASE/assets/{}" | grep -Eiaq "$WORDS" && echo "{}"' > "$W/hits" 2>/dev/null
	if [ -s "$W/hits" ]; then while read -r f; do bad "/assets/$f"; done < "$W/hits"; else ok "every /assets file is clean"; fi
	out=$("$REPO/ops/stack.sh" exec -T backend bench --site "$site" execute estate_ops.branding.scan_site 2>&1 | tail -1)
	if [ "$out" = "[]" ]; then ok "settings and configuration records are clean"; else bad "records: $out"; fi
done

echo
[ "$fails" -eq 0 ] && echo "ALL CLEAN" || { echo "$fails FAILED"; exit 1; }
