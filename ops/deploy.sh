#!/usr/bin/env bash
# Deploy main to the running stack, step by step; ANY failing step stops the deploy with DEPLOY-FAILED: <step> and a non-zero exit.
# Nothing is softened: a failed migrate, check account, cron checkout, seed, clickthrough or check_stack fails the whole deploy.
#
#   ops/deploy.sh          deploy (about 25 minutes)
#   ops/deploy.sh --plan   print the steps in order and stop
#
# Run it from the checkout that is on main (~/estavo-main), after reading docs/known-pitfalls.md (the entry count is printed first).
# Overrides (tests use them): ESTAVO_ROOT, ESTAVO_CRON, ESTAVO_SITES (sites to migrate), ESTAVO_TENANTS (staging tenants to check),
# ESTAVO_DEMO_SITE, ESTAVO_SKIP_BRANCH_CHECK=1.
set -uo pipefail
ROOT="${ESTAVO_ROOT:-$HOME/estavo-main}"
CRON="${ESTAVO_CRON:-$HOME/estavo-cron}"
DEMO="${ESTAVO_DEMO_SITE:-demo-estate.flexsourceltd.com}"
SITES="${ESTAVO_SITES:-demo-estate.flexsourceltd.com rent-portal.flexsourceltd.com master.admin.flexsource.internal}"
TENANTS="${ESTAVO_TENANTS:-demo-estate rent-portal}"
PLAN=0
[ "${1:-}" = "--plan" ] && PLAN=1

cd "$ROOT" || { echo "DEPLOY-FAILED: no checkout at $ROOT"; exit 1; }
N=0
step() {  # step <name> <command...>
	N=$((N + 1))
	echo "== step $N: $1"
	shift
	[ "$PLAN" = 1 ] && return 0
	"$@" || { echo "DEPLOY-FAILED: step $N ($*)"; exit 1; }
}

pitfalls() {
	echo "== known pitfalls (docs/known-pitfalls.md, $(grep -c '^- \*\*' docs/known-pitfalls.md) entries, last changed $(git log -1 --format=%cd --date=short -- docs/known-pitfalls.md)): read before each deploy"
}

released() {  # the checkout is main and is exactly what origin has
	git fetch -q origin || return 1
	[ "${ESTAVO_SKIP_BRANCH_CHECK:-0}" = 1 ] && return 0
	[ "$(git branch --show-current)" = main ] || { echo "not on main"; return 1; }
	[ -z "$(git status --porcelain --untracked-files=no)" ] || { echo "uncommitted changes"; return 1; }
	[ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] || { echo "main is not at origin/main (pull it first)"; return 1; }
}

migrate() { ops/stack.sh exec -T backend bench --site "$1" migrate; }

check_accounts() { local t; for t in $TENANTS; do ops/tenant.py check-account "$t" || return 1; done; }

# cron and the runner run from $CRON: it must be on the released commit, and the deploy fails if it is not
cron_checkout() {
	git -C "$ROOT" fetch -q origin || return 1
	git -C "$CRON" fetch -q origin && git -C "$CRON" checkout -q --detach origin/main || return 1
	[ "$(git -C "$CRON" rev-parse HEAD)" = "$(git -C "$ROOT" rev-parse origin/main)" ] || { echo "CRON-CHECKOUT-NOT-AT-RELEASE"; return 1; }
}

pitfalls
step "the checkout is main and released" released
step "build the image" ops/build_image.sh main
step "sync the stack files" ops/stack.sh sync
step "bring the stack up" ops/stack.sh up -d
step "bring the admin channel up (admin-up)" ops/stack.sh admin-up
for s in $SITES; do step "migrate $s" migrate "$s"; done
step "reload the tenant map" ops/stack.sh reload-map
step "check accounts of the staging tenants" check_accounts
step "cron checkout at the release" cron_checkout
step "seed the service records on the demo site" ops/stack.sh exec -T backend bench --site "$DEMO" execute estate_ops.demo_seed.seed_service_records
step "clickthrough (record forms and guest pages)" ops/clickthrough.sh "$DEMO"
step "check_stack" ops/check_stack.sh
[ "$PLAN" = 1 ] && { echo "PLAN-ONLY: $N steps"; exit 0; }
echo "DEPLOY-DONE ($N steps)"
