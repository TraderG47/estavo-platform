#!/bin/bash
# Build the ESTAVO platform image LOCALLY (no registry, no login): estavo-platform:base-<hash> and estavo-platform:<tag>.
#
#   ops/build_image.sh [tag]        tag defaults to "dev"
#
# Same recipe as .github/workflows/image.yml (pinned frappe_docker + Frappe + ERPNext base, then one layer holding the
# app), but nothing is pushed anywhere. The base is rebuilt only when its hash (pins, constraints, dependencies) changes.
# Work files live in $ESTAVO_STACK/build (default ~/estavo-stack/build).
set -euo pipefail

TAG=${1:-dev}
REPO=$(cd "$(dirname "$0")/.." && pwd)
STACK=${ESTAVO_STACK:-$HOME/estavo-stack}
IMAGE=estavo-platform
case "$IMAGE" in *estate-erp*|*estate_ops*) echo "refusing image name $IMAGE"; exit 1;; esac

set -a; . "$REPO/ci/image/pins.env"; set +a
WORK="$STACK/build"
mkdir -p "$WORK"
FD="$WORK/frappe_docker"

# A clean frappe_docker at the pinned commit every time (prepare_base.py edits its Containerfile).
rm -rf "$FD"
git -c advice.detachedHead=false clone --quiet https://github.com/frappe/frappe_docker "$FD"
git -C "$FD" -c advice.detachedHead=false checkout --quiet "$FRAPPE_DOCKER_SHA"

# The pinned Frappe and ERPNext tags must still point at the pinned commits.
check() {
	got=$(git ls-remote --tags "https://github.com/$1" "refs/tags/$2" "refs/tags/$2^{}" | awk '{print $1}' | tail -1)
	[ "$got" = "$3" ] || { echo "PIN FAILED: $1 $2 is $got, expected $3"; exit 1; }
}
check frappe/frappe "$FRAPPE_BRANCH" "$FRAPPE_SHA"
check frappe/erpnext "$ERPNEXT_BRANCH" "$ERPNEXT_SHA"

BASE_TAG=$(python3 "$REPO/ci/image/prepare_base.py" "$REPO" "$FD")
if docker image inspect "$IMAGE:$BASE_TAG" >/dev/null 2>&1; then
	echo "base $IMAGE:$BASE_TAG exists: not rebuilt"
else
	echo "building base $IMAGE:$BASE_TAG"
	docker buildx build --load \
		--file "$FD/images/custom/Containerfile" \
		--build-arg "FRAPPE_BRANCH=$FRAPPE_BRANCH" \
		--build-arg "CACHE_BUST=$BASE_TAG" \
		--secret "id=apps_json,src=$FD/apps.json" \
		--tag "$IMAGE:$BASE_TAG" \
		"$FD"
fi

# The release layer is built from a clean export of HEAD, so uncommitted files never end up in the image.
SRC="$WORK/src"
rm -rf "$SRC"; mkdir -p "$SRC"
git -C "$REPO" archive HEAD | tar -x -C "$SRC"
COMMIT=$(git -C "$REPO" rev-parse HEAD)
[ -z "$(git -C "$REPO" status --porcelain)" ] || echo "note: the working tree has uncommitted changes; the image is built from HEAD ($COMMIT)"

docker buildx build --load \
	--file "$SRC/ci/image/Containerfile.release" \
	--build-context "estate_ops=$SRC" \
	--build-arg "BASE=$IMAGE:$BASE_TAG" \
	--build-arg "COMMIT=$COMMIT" \
	--tag "$IMAGE:$TAG" \
	"$SRC"

"$REPO/ci/image/gate.sh" "$IMAGE:$TAG" "$SRC"
echo "built $IMAGE:$TAG (app commit $COMMIT) on $IMAGE:$BASE_TAG"
