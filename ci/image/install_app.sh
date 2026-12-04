#!/bin/bash
# Add estate_ops to a base image (run by Containerfile.release as one RUN step, so only new files are stored).
set -euo pipefail
COMMIT=${1:?usage: install_app.sh <estate_ops commit>}
cd /home/frappe/frappe-bench
umask 0002
export PYTHONDONTWRITEBYTECODE=1   # or bench would write .pyc files for Frappe into the release layer
# Scratch files (yarn, Node's compile cache) go to one directory that is deleted before the layer is saved.
export TMPDIR=$(mktemp -d)
trap 'rm -rf "$TMPDIR"' EXIT

[ ! -e apps/estate_ops ] || { echo "this base already contains estate_ops"; exit 1; }
[ ! -e sites/assets ] || { echo "unexpected sites/assets in the base"; exit 1; }
mkdir apps/estate_ops
tar -C /src --exclude=./.git -cf - . | tar -C apps/estate_ops -xf -
chmod -R g=u apps/estate_ops

uv pip install --no-cache --no-deps --python env/bin/python -e apps/estate_ops

# Every dependency estate_ops declares must already be in the base.
env/bin/python - <<'PY'
import tomllib
from importlib.metadata import version
from packaging.requirements import Requirement
for text in tomllib.load(open("apps/estate_ops/pyproject.toml", "rb"))["project"]["dependencies"]:
    req = Requirement(text)
    assert req.specifier.contains(version(req.name), prereleases=True), f"{text}: base has {version(req.name)}"
    print("dependency in base:", req.name, version(req.name))
PY

# Register the app the way bench does.
COMMIT="$COMMIT" env/bin/python - <<'PY'
import json, os, pathlib, re
txt = pathlib.Path("sites/apps.txt")
txt.write_text("\n".join(txt.read_text().split() + ["estate_ops"]))
registry = pathlib.Path("sites/apps.json")
apps = json.loads(registry.read_text())
version = re.search(r'__version__\s*=\s*["\']([^"\']+)', open("apps/estate_ops/estate_ops/__init__.py").read()).group(1)
apps["estate_ops"] = {"is_repo": True, "resolution": {"commit_hash": os.environ["COMMIT"], "branch": "main"},
                      "required": [], "idx": len(apps) + 1, "version": version}
registry.write_text(json.dumps(apps, indent=4))
PY

# Assets. The base keeps them in ./assets (the container entrypoint links sites/assets to it at start), so give bench
# the same link while it builds, then remove it.
cp assets/assets.json $TMPDIR/before-assets.json
cp assets/assets-rtl.json $TMPDIR/before-assets-rtl.json
ln -s "$PWD/assets" sites/assets
bench build --app estate_ops --production
rm sites/assets
rm -f config/bench_build.lock

# The build must only ADD to Frappe's and ERPNext's manifests, never change or drop an entry.
env/bin/python - <<'PY'
import json, os
for name in ("assets", "assets-rtl"):
    old = json.load(open(os.environ["TMPDIR"] + f"/before-{name}.json"))
    new = json.load(open(f"assets/{name}.json"))
    lost = sorted(k for k, v in old.items() if new.get(k) != v)
    assert not lost, f"{name}.json: base entries changed or lost: {lost[:5]}"
    print(f"{name}.json: {len(old)} base entries unchanged, {len(set(new) - set(old))} added")
PY
[ "$(readlink assets/estate_ops)" = "$PWD/apps/estate_ops/estate_ops/public" ] || { echo "assets/estate_ops link missing"; exit 1; }
