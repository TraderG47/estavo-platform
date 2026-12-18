#!/bin/bash
# Regenerate ci/constraints.txt FROM THE PINNED TAGS (ci/image/pins.env), for an upgrade of Frappe/ERPNext before any
# image exists. (ci/regen_constraints.sh instead freezes a tested image.)
#
#   ci/resolve_constraints.sh > /tmp/constraints.txt     then review the diff, move it over ci/constraints.txt, commit.
#
# Resolves Frappe's and ERPNext's dependencies (pyproject.toml at the pinned tags) plus estate_ops' own, with uv on
# Python 3.14 / linux x86_64 in a throwaway python:3.14-trixie container. The current ci/constraints.txt is passed as
# preferences, so a pin moves only when the new tags require it. Editable apps (frappe-flow, installed from Frappe's
# flow/harness) are left out, as regen_constraints.sh does. Existing spellings of package names are kept.
set -euo pipefail
cd "$(dirname "$0")/.."
. ci/image/pins.env
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
curl -fsS "https://raw.githubusercontent.com/frappe/frappe/$FRAPPE_BRANCH/pyproject.toml" > "$W/frappe.toml"
curl -fsS "https://raw.githubusercontent.com/frappe/erpnext/$ERPNEXT_BRANCH/pyproject.toml" > "$W/erpnext.toml"
cp pyproject.toml "$W/estate_ops.toml"
grep -v '^#' ci/constraints.txt > "$W/out.txt"
cp "$W/out.txt" "$W/prefs.txt"
docker run --rm -v "$W:/w" -w /w python:3.14-trixie bash -ec '
  pip -q install --root-user-action=ignore "uv==0.9.*" >/dev/null
  python3 - <<EOF
import tomllib, pathlib
deps = []
for f in ("frappe.toml", "erpnext.toml", "estate_ops.toml"):
    deps += tomllib.loads(pathlib.Path(f).read_text())["project"]["dependencies"]
pathlib.Path("requirements.in").write_text("\n".join(deps) + "\n")
EOF
  uv pip compile --quiet --no-header --no-annotate --python-version 3.14 \
    --python-platform x86_64-unknown-linux-gnu requirements.in -o out.txt' >&2
echo "# Python pins for the ESTAVO platform image, resolved from frappe $FRAPPE_BRANCH, erpnext $ERPNEXT_BRANCH and estate_ops (ci/resolve_constraints.sh, uv, Python 3.14), applied at build time as PIP_CONSTRAINT/UV_CONSTRAINT."
echo "# Do not edit by hand. Regenerate deliberately: ci/resolve_constraints.sh for a Frappe upgrade, ci/regen_constraints.sh from a tested image."
python3 - "$W/prefs.txt" "$W/out.txt" <<'EOF'
import re, sys
norm = lambda n: re.sub(r"[-_.]+", "-", n).lower()
def name(line): return re.split(r"\s*(?:==| @ )", line, maxsplit=1)[0]
spelling = {norm(name(l)): name(l) for l in open(sys.argv[1]) if l.strip()}
out = []
for l in open(sys.argv[2]):
    l = l.strip()
    if not l or l.startswith("#") or norm(name(l)) in {"frappe-flow", "frappe", "erpnext", "estate-ops"}:
        continue
    n = name(l)
    out.append(spelling.get(norm(n), n) + l[len(n):])
print("\n".join(sorted(out, key=str.upper)))  # str.upper: same order as LC_ALL=C sort -f
EOF
