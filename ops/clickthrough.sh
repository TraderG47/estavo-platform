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
# It signs in as the tenant's CHECK ACCOUNT (ops/tenant.py check-account), never with a Master link: every use of a Master link mails alerts@, and checks that
# did it several times a day taught everyone to ignore the alert. Staging tenants only; a customer tenant's desk is never opened by a check.
case "$(python3 "$REPO/ops/registry.py" get "$TENANT" staging 2>/dev/null)" in 1|True|true) ;; *) echo "$TENANT is not a staging tenant: checks never open a customer tenant's desk" >&2; exit 2 ;; esac
SITE=$(python3 "$REPO/ops/registry.py" list | awk -F'\t' -v t="$TENANT" '$1 == t {print $2}')
CHK="$STACK/secrets/checks/$SITE.check"
[ -f "$CHK" ] || { echo "no check account for $TENANT: ops/tenant.py check-account $TENANT" >&2; exit 2; }
# with the admin channel enforced a check account (admin-only) signs in only on https://<tenant>.admin.flexsource.internal:<port>: the browser goes there,
# mapped to the admin frontend's bind; otherwise to the public site on the public frontend
if [ "${ESTAVO_ADMIN_ENFORCE:-0}" = 1 ]; then ORIGIN="https://$TENANT.admin.flexsource.internal:${ESTAVO_ADMIN_PORT:-8044}"; TARGET="${ESTAVO_ADMIN_BIND}:${ESTAVO_ADMIN_PORT:-8044}"
else ORIGIN="http://$SITE"; TARGET="$ESTAVO_BIND:$ESTAVO_HTTP_PORT"; fi
# the guest links the browser opens (a pay link, a notice link, a rent registration link) are made on the site by ops/tenant.py page-links into a file in $OUT (never printed);
# a demo estate gets the demo records they need. Guests and residents are on the PUBLIC site name whatever the admin channel does.
SEED=; case "$SITE" in demo-*) SEED=--seed ;; esac
rm -f "$OUT/links.json"
python3 "$REPO/ops/tenant.py" page-links "$TENANT" --out "$OUT/links.json" $SEED >/dev/null || echo "page-links failed: the public link pages will be reported as having no link" >&2
[ -f "$OUT/links.json" ] && chmod 644 "$OUT/links.json"
PUBLIC_ORIGIN="http://$SITE"; PUBLIC_TARGET="$ESTAVO_BIND:$ESTAVO_HTTP_PORT"
docker run --rm --network host --user frappe \
	-v "$REPO/ops/clickthrough.py:/opt/clickthrough.py:ro" \
	-v "$OUT:/out" \
	-v "$CHK:/run/check.pw:ro" \
	--entrypoint /home/frappe/frappe-bench/env/bin/python "$ESTAVO_IMAGE" /opt/clickthrough.py "$SITE" "$TARGET" - "$ORIGIN" "$PUBLIC_ORIGIN" "$PUBLIC_TARGET"
echo "screenshots and report.json: $OUT"
