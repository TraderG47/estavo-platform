#!/bin/bash
# Leak gate and pin check for a built image, run before anything is pushed. Fails on any hit.
#   gate.sh <image ref> <estate_ops dir>     (GH_TOKEN, if set, is also searched for by value)
set -u
REF=$1; APP=$2
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
fail=0
docker history --no-trunc "$REF" > "$W/history.txt"
printf '%s\n' "${GH_TOKEN:-no-token-in-this-environment}" > "$W/tok"
grep -qFf "$W/tok" "$W/history.txt" && { echo "LEAK: token value in docker history"; fail=1; }
grep -Eq 'ghp_|ghs_|gho_|github_pat_|x-access-token|token=' "$W/history.txt" && { echo "LEAK: token pattern in docker history"; fail=1; }
chmod 644 "$W/tok"
docker run --rm --user root --entrypoint bash -v "$W/tok:/tok:ro" "$REF" -c '
  hits=$(grep -rIl --exclude-dir=node_modules --exclude-dir=.github --exclude=gate.sh \
          -e "$(cat /tok)" -e "x-access-token" -e "github_pat_" \
          /home/frappe/frappe-bench/apps /home/frappe/frappe-bench/sites /home/frappe/.bashrc /root /etc 2>/dev/null | head)
  [ -z "$hits" ] || { echo "LEAK in filesystem:"; echo "$hits"; exit 3; }
  ! ls -d /home/frappe/frappe-bench/apps/*/.git >/dev/null 2>&1 || { echo "LEAK: .git directory in apps"; exit 3; }
' || fail=1
[ "$fail" = 0 ] || { echo "Leak gate FAILED for $REF: nothing is pushed."; exit 1; }
echo "Leak gate passed: $REF"
docker run --rm --entrypoint bash "$REF" -c 'env/bin/pip freeze' | grep -v -e '^#' -e '^-e ' | LC_ALL=C sort -f > "$W/frozen.txt"
grep -v '^#' "$APP/ci/constraints.txt" | LC_ALL=C sort -f > "$W/pinned.txt"
diff "$W/pinned.txt" "$W/frozen.txt" || { echo "PIN CHECK FAILED: $REF differs from ci/constraints.txt"; exit 1; }
echo "Pin check passed: $(wc -l < "$W/frozen.txt") packages identical to the constraints file."
