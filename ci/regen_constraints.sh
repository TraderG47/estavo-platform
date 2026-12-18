#!/bin/bash
# Regenerate the Python pins DELIBERATELY, from an image you have tested and trust (normally the running release).
# Usage:  ci/regen_constraints.sh <image-ref> > ci/constraints.txt     then review the diff and commit.
# The image is normally ghcr.io/traderg47/estavo-platform:estavo-16-...; the current pins still come from Kingsbay's
# estate-erp:16-2026-11-28a (see the header of ci/constraints.txt) until they are regenerated from the first ESTAVO release.
# Skips the editable apps (frappe, erpnext, estate_ops, frappe-flow): those come from their own source.
set -eu
IMG=${1:?usage: regen_constraints.sh <image-ref>}
echo "# Python pins for the ESTAVO platform image: exact versions from $IMG (pip freeze), applied at build time as PIP_CONSTRAINT/UV_CONSTRAINT."
echo "# Do not edit by hand. Regenerate deliberately (procedure: estate-erp/docs/dependency-pins.md), from a trusted ghcr.io/traderg47/estavo-platform image."
docker run --rm --entrypoint bash "$IMG" -c 'env/bin/pip freeze' | grep -v -e '^#' -e '^-e ' | LC_ALL=C sort -f
