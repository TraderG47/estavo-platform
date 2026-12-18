#!/bin/bash
# Click through one site's main desk and portal pages in headless Chromium (ops/clickthrough.py). Runs in a throwaway
# container from the ESTAVO image on the host network; the Administrator password file is mounted read-only, never shown.
set -euo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd)
STACK=${ESTAVO_STACK:-$HOME/estavo-stack}
SITE=${1:?usage: ops/clickthrough.sh <site>}
set -a; . "$STACK/.env"; set +a
OUT="$STACK/clickthrough/$SITE"
mkdir -p "$OUT" && chmod 777 "$OUT"
docker run --rm --network host --user frappe \
	-v "$REPO/ops/clickthrough.py:/opt/clickthrough.py:ro" \
	-v "$STACK/secrets/sites/$SITE.admin:/run/secrets/admin:ro" \
	-v "$OUT:/out" \
	--entrypoint /home/frappe/frappe-bench/env/bin/python "$ESTAVO_IMAGE" /opt/clickthrough.py "$SITE" "$ESTAVO_BIND:$ESTAVO_HTTP_PORT"
echo "screenshots and report.json: $OUT"
