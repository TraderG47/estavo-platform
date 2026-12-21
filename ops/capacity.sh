#!/bin/bash
# Capacity per site (spec section 11): database size, files size and queued background jobs, for every tenant site of
# this bench. Workers and queues are shared, so the queue depth is shown per site.
#
#   ops/capacity.sh
set -uo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd)
STACK=${ESTAVO_STACK:-$HOME/estavo-stack}
set -a; . "$STACK/.env"; set +a
S="$REPO/ops/stack.sh"

printf "%-38s %10s %10s %8s\n" site "db MB" "files MB" "queued"
python3 "$REPO/ops/registry.py" list --bench "$ESTAVO_BENCH" | while IFS=$'\t' read -r tid site _code _type _bench status; do
	[ "$status" = active ] || continue
	db=$("$S" exec -T backend bench --site "$site" mariadb -N -e \
		"select round(sum(data_length + index_length) / 1048576, 1) from information_schema.tables where table_schema = database()" 2>/dev/null | tail -1)
	files=$("$S" exec -T backend du -sm "sites/$site/public/files" "sites/$site/private/files" 2>/dev/null | awk '{s += $1} END {print s + 0}')
	queued=$("$S" exec -T backend bench --site "$site" execute frappe.utils.background_jobs.get_jobs --kwargs "{'site': '$site', 'key': 'job_name'}" 2>/dev/null \
		| tail -1 | python3 -c "import json,sys
try: print(sum(len(v) for v in json.load(sys.stdin).values()))
except Exception: print('?')")
	printf "%-38s %10s %10s %8s\n" "$site" "${db:-?}" "${files:-?}" "$queued"
done
docker stats --no-stream --format '{{.Name}}\t{{.MemUsage}}' | grep '^estavo-' | sort
