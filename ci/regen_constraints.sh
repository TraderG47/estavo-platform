#!/bin/bash
# Regenerate the Python pins DELIBERATELY, from an image you have tested and trust (normally the running release).
# Usage:  ci/regen_constraints.sh <image-ref> > ci/constraints.txt     then review the diff and commit.
# Skips the editable apps (frappe, erpnext, estate_ops, frappe-flow): those come from their own source.
set -eu
IMG=${1:?usage: regen_constraints.sh <image-ref>}
echo "# Python pins for the Kingsbay image: exact versions from $IMG (pip freeze), applied at build time as PIP_CONSTRAINT/UV_CONSTRAINT."
echo "# Do not edit by hand. Regenerate deliberately: see estate-erp/docs/dependency-pins.md"
docker run --rm --entrypoint bash "$IMG" -c 'env/bin/pip freeze' | grep -v -e '^#' -e '^-e ' | LC_ALL=C sort -f
