#!/usr/bin/env python3
"""Prepare a checkout of frappe_docker (at the pinned commit) to build the BASE image, and print the base tag.

    prepare_base.py <estate_ops dir> <frappe_docker dir>

The base holds frappe_docker, Frappe, ERPNext and every pinned Python package (estate_ops' dependencies included),
but NOT estate_ops. Used by .github/workflows/image.yml and by the local fallback (estate-erp/docs/deploy.md).
"""
import ast
import hashlib
import json
import pathlib
import re
import shutil
import sys

app, fd = (pathlib.Path(a) for a in sys.argv[1:3])
pins = dict(
    line.split("=", 1) for line in (app / "ci/image/pins.env").read_text().splitlines()
    if line.strip() and not line.startswith("#"))
# The dependency list is read without tomllib, so this also runs on a host Python older than 3.11.
block = re.search(r"^dependencies = \[\n(.*?)^\]", (app / "pyproject.toml").read_text(), re.M | re.S).group(1)
dependencies = ast.literal_eval("[" + block + "\n]")
requirements = "".join(dep + "\n" for dep in sorted(dependencies))

digest = hashlib.sha256()
for part in (json.dumps(pins, sort_keys=True), requirements,
             (app / "ci/constraints.txt").read_text(), pathlib.Path(__file__).read_text()):
    digest.update(part.encode() + b"\0")

shutil.copy(app / "ci/constraints.txt", fd / "constraints.txt")
(fd / "estate_ops-requirements.txt").write_text(requirements)
(fd / "apps.json").write_text(json.dumps(
    [{"url": "https://github.com/frappe/erpnext", "branch": pins["ERPNEXT_BRANCH"]}]))

# Two additions to the BUILDER stage of the pinned Containerfile; nothing else is edited.
containerfile = fd / "images/custom/Containerfile"
text = containerfile.read_text()
before = "# Apply group permissions after app installation and cleanup, before the runtime COPY.\n"
after = "FROM base AS backend\n"
assert text.count(before) == 1 and text.count(after) == 1, "Containerfile anchors not found exactly once"
text = text.replace(before, (
    "COPY --chown=1000:0 constraints.txt estate_ops-requirements.txt /opt/\n"
    "ENV PIP_CONSTRAINT=/opt/constraints.txt UV_CONSTRAINT=/opt/constraints.txt\n\n") + before)
text = text.replace(after, (
    "# estate_ops' Python dependencies live in the base, so a release layer installs nothing but estate_ops.\n"
    "# Only the files this install creates get group permissions (g=u, as frappe_docker gives the rest): a chmod -R of the\n"
    "# whole env would copy every file of the previous layer into this one (overlay copy-up), over an hour on a slow disk.\n"
    "# A marker made just before the install lets -cnewer (change time, which no archive can preserve) select exactly what\n"
    "# the install created or changed.\n"
    "RUN cd /home/frappe/frappe-bench \\\n"
    "  && umask 0002 && touch /tmp/.before-estate-ops-deps \\\n"
    "  && uv pip install --no-cache --python env/bin/python -r /opt/estate_ops-requirements.txt \\\n"
    "  && find env -cnewer /tmp/.before-estate-ops-deps -exec chmod g=u {} + \\\n"
    "  && rm /tmp/.before-estate-ops-deps\n\n") + after)
containerfile.write_text(text)

print("base-" + digest.hexdigest()[:12])
