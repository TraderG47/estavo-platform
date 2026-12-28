#!/bin/bash
# Click through one site's main desk and portal pages in headless Chromium (ops/clickthrough.py). Runs in a throwaway
# container from the ESTAVO image on the host network. It enters desk through a one-time Master link (ops/master.py),
# never with the Administrator password, which is refused over HTTP (spec section 10).
set -euo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd)
STACK=${ESTAVO_STACK:-$HOME/estavo-stack}
SITE=${1:?usage: ops/clickthrough.sh <site>   (the site name as the registry lists it, e.g. demo-estate.flexsourceltd.com)}
set -a; . "$STACK/.env"; set +a
OUT="$STACK/clickthrough/$SITE"
mkdir -p "$OUT" && chmod 777 "$OUT"
TENANT=$(python3 "$REPO/ops/registry.py" list | awk -F'\t' -v s="$SITE" '$2 == s || $1 == s {print $1; exit}')
[ -n "$TENANT" ] || { echo "no tenant or site called '$SITE' in the registry" >&2; exit 2; }
URL=$(python3 "$REPO/ops/master.py" open "$TENANT" --reason "clickthrough.sh" 2>/dev/null) || { echo "could not mint a Master link for $TENANT (ops/master.py open)" >&2; exit 2; }
# with the admin channel enforced a Master link works only on https://<tenant>.admin.flexsource.internal:<port> (spec section 10): the browser goes there,
# mapped to the admin frontend's bind; otherwise to the public site on the public frontend
ORIGIN=$(printf '%s' "$URL" | sed -E 's#^(https?://[^/]+)/.*#\1#')
LINK="/${URL#*://*/}"
case "$ORIGIN" in
	*admin.flexsource.internal*) TARGET="${ESTAVO_ADMIN_BIND}:${ESTAVO_ADMIN_PORT:-8044}" ;;
	*) TARGET="$ESTAVO_BIND:$ESTAVO_HTTP_PORT" ;;
esac
SITE=$(python3 "$REPO/ops/registry.py" list | awk -F'\t' -v t="$TENANT" '$1 == t {print $2}')
docker run --rm --network host --user frappe \
	-v "$REPO/ops/clickthrough.py:/opt/clickthrough.py:ro" \
	-v "$OUT:/out" \
	--entrypoint /home/frappe/frappe-bench/env/bin/python "$ESTAVO_IMAGE" /opt/clickthrough.py "$SITE" "$TARGET" "$LINK" "$ORIGIN"
echo "screenshots and report.json: $OUT"
