#!/usr/bin/env bash
# Run against the local seeded Compose database. Each round resets enrollment data.
set -euo pipefail
cd "$(dirname "$0")/.."

if docker compose version >/dev/null 2>&1; then
  compose=(docker compose -f docker-compose.yml)
elif docker-compose version >/dev/null 2>&1; then
  compose=(docker-compose -f docker-compose.yml)
else
  echo 'Docker Compose is required.' >&2
  exit 1
fi

no_redis=(-f bench/compose.no-redis.yml)
STUDENTS="${STUDENTS:-200}"
MODE="${MODE:-burst}"
API_WORKERS="${API_WORKERS:-2}"
if ! [[ "$STUDENTS" =~ ^[1-9][0-9]{0,2}$ ]] || (( STUDENTS > 500 )); then
  echo 'STUDENTS must be between 1 and 500.' >&2
  exit 1
fi
if [[ "$MODE" != burst && "$MODE" != ramping ]]; then
  echo 'MODE must be burst or ramping.' >&2
  exit 1
fi

# Check override support before performing any database resets.
"${compose[@]}" "${no_redis[@]}" config --quiet
results="bench/results/$(date +%F)"
mkdir -p "$results"

psql_pg() {
  "${compose[@]}" exec -T pg sh -c \
    'exec psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"' psql "$@"
}

wait_for_api() {
  local status attempt
  for (( attempt = 0; attempt < 90; attempt++ )); do
    status="$(docker inspect -f '{{.State.Health.Status}}' cs_api)"
    case "$status" in
      healthy) return 0 ;;
      unhealthy) break ;;
    esac
    sleep 2
  done
  echo 'cs_api did not become healthy.' >&2
  "${compose[@]}" logs --tail 30 api >&2
  return 1
}

rebuild_api() {
  local strategy="$1" isolation="$2"
  shift 2
  ENROLLMENT_STRATEGY="$strategy" DATABASE_ISOLATION="$isolation" API_WORKERS="$API_WORKERS" \
    "${compose[@]}" "$@" up -d --force-recreate --no-deps api || return
  wait_for_api
}

restore_api() {
  local result=$?
  if ! rebuild_api V3 READ_COMMITTED; then
    echo 'Failed to restore the default API configuration.' >&2
    if (( result == 0 )); then result=1; fi
  fi
  exit "$result"
}

run_k6() {
  local script="$1" summary="$2"
  shift 2
  docker run --rm --network "$network" --user "$(id -u):$(id -g)" \
    -v "$PWD/bench:/bench" grafana/k6 run --summary-export "/bench/${summary#bench/}" \
    -e BASE=http://api:8000 -e TOKENS_FILE=/bench/tokens.json "$@" "/bench/$script"
}

# Start the project services, then read the JWT secret resolved by Compose.
API_WORKERS="$API_WORKERS" "${compose[@]}" up -d api
trap restore_api EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
wait_for_api
network="$(docker inspect -f '{{range $name, $net := .NetworkSettings.Networks}}{{range $net.Aliases}}{{if eq . "api"}}{{println $name}}{{end}}{{end}}{{end}}' cs_api)"
if [[ -z "$network" || "$network" == *$'\n'* ]]; then
  echo 'Expected one Compose network with the api alias on cs_api.' >&2
  exit 1
fi
jwt_secret="$("${compose[@]}" exec -T api sh -c 'printf "%s" "$JWT_SECRET"' </dev/null)"
JWT_SECRET="$jwt_secret" \
  python3 bench/gen_tokens.py --count 500
unset jwt_secret

while read -r strategy isolation <&3; do
  label="grab_${strategy}_${isolation}"
  printf '\n==> %s\n' "$label"
  psql_pg -f /workspace/sql/03_reset.sql </dev/null
  rebuild_api "$strategy" "$isolation"
  "${compose[@]}" exec -T api python -c '
import urllib.request
request = urllib.request.Request("http://127.0.0.1:8000/api/v1/dev/selection/open", method="POST")
with urllib.request.urlopen(request, timeout=10) as response:
    print(response.read().decode())
' </dev/null

  # Save the database snapshot even if k6 exits with an infrastructure error.
  k6_status=0
  run_k6 k6_grab.js "$results/$label.json" \
    -e "STUDENTS=$STUDENTS" -e "MODE=$MODE" -e "ITERATIONS=${ITERATIONS:-1}" \
    -e TARGET_SECTION_ID=1 || k6_status=$?
  psql_pg -f /workspace/bench/reconcile.sql -f - > "$results/${label}_db.txt" <<'SQL'
SELECT id, enrolled_count, capacity,
       (SELECT count(*) FROM enrollments WHERE section_id = s.id AND status = 'ACTIVE') AS active,
       (SELECT count(*) FROM waitlist_entries WHERE section_id = s.id AND status = 'WAITING') AS waiting
FROM sections s
WHERE s.id = 1;

SELECT datname, blks_hit, blks_read,
       round(100.0 * blks_hit / nullif(blks_hit + blks_read, 0), 2) AS buffer_hit_pct
FROM pg_stat_database
WHERE datname = current_database();
SQL
  if (( k6_status != 0 )); then exit "$k6_status"; fi
done 3<<'MATRIX'
V0 READ_COMMITTED
V0 REPEATABLE_READ
V0 SERIALIZABLE
V1 READ_COMMITTED
V1 REPEATABLE_READ
V2 READ_COMMITTED
V2 REPEATABLE_READ
V3 READ_COMMITTED
V3 SERIALIZABLE
MATRIX

# Use the same clean dataset and API settings for both sides of S2.
psql_pg -f /workspace/sql/03_reset.sql </dev/null
browse_args=(-e "VUS=${VUS:-100}" -e "DURATION=${DURATION:-30s}" -e "COURSE_TERM=${COURSE_TERM:-2026-FALL}")
printf '\n==> Browse with Redis\n'
rebuild_api V3 READ_COMMITTED
run_k6 k6_browse.js "$results/browse_redis_on.json" "${browse_args[@]}"

printf '\n==> Browse without Redis\n'
rebuild_api V3 READ_COMMITTED "${no_redis[@]}"
run_k6 k6_browse.js "$results/browse_redis_off.json" "${browse_args[@]}"
