#!/bin/bash
# Prints each registry file with changes that are not committed (ops/tenants/*.yaml, ops/platform.yaml), one per line, for check_stack to warn about.
# A client made with New client, or a webhook set with netavo-webhook, exists only on this host's disk until its registry file is committed. Always exits 0.
#   ops/registry_dirty.sh [repo]
REPO=${1:-$(cd "$(dirname "$0")/.." && pwd)}
git -C "$REPO" status --porcelain --untracked-files=all -- ops/tenants ops/platform.yaml 2>/dev/null | sed -e 's/^...//'
exit 0
