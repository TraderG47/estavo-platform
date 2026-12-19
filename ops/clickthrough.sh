#!/bin/bash
# Click through one site's main desk and portal pages in headless Chromium (ops/clickthrough.py). Runs in a throwaway
# container from the ESTAVO image on the host network. It enters desk through a one-time Master link (ops/master.py),
# never with the Administrator password, which is refused over HTTP (spec section 10).
set -euo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd)
STACK=${ESTAVO_STACK:-$HOME/estavo-stack}
SITE=${1:?usage: ops/clickthrough.sh <site>}
set -a; . "$STACK/.env"; set +a
OUT="$STACK/clickthrough/$SITE"
mkdir -p "$OUT" && chmod 777 "$OUT"
TENANT=$(python3 "$REPO/ops/registry.py" list | awk -F'\t' -v s="$SITE" '$2 == s {print $1}')
URL=$(python3 "$REPO/ops/master.py" open "$TENANT" --reason "clickthrough.sh" 2>/dev/null)
LINK="/${URL#https://*/}"
docker run --rm --network host --user frappe \
	-v "$REPO/ops/clickthrough.py:/opt/clickthrough.py:ro" \
	-v "$OUT:/out" \
	--entrypoint /home/frappe/frappe-bench/env/bin/python "$ESTAVO_IMAGE" /opt/clickthrough.py "$SITE" "$ESTAVO_BIND:$ESTAVO_HTTP_PORT" "$LINK"
echo "screenshots and report.json: $OUT"
