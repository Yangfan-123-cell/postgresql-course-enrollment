#!/usr/bin/env bash
# Run against the local seeded Compose database. Resets enrollment data and applies 0002.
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

psql_pg() {
  "${compose[@]}" exec -T pg sh -c \
    'exec psql -X -P pager=off -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"' psql "$@"
}

alembic_api() {
  "${compose[@]}" exec -T api alembic "$@" </dev/null
}

reset_enrollments() {
  psql_pg -f /workspace/sql/03_reset.sql </dev/null
}

cleanup() {
  local result=$?
  if ! reset_enrollments; then
    echo 'Failed to reset enrollment data after the EXPLAIN experiment.' >&2
    if (( result == 0 )); then result=1; fi
  fi
  exit "$result"
}

analyze_tables() {
  psql_pg -c 'ANALYZE users, courses, sections, enrollments, audit_log;' </dev/null
}

explain_queries() {
  psql_pg <<'SQL'
\echo === Experiment indexes ===
SELECT indexname
FROM pg_indexes
WHERE schemaname = current_schema()
  AND indexname IN ('idx_enrollments_section_status', 'idx_courses_dept_archived',
                    'idx_sections_term_hot', 'idx_enrollments_student_status')
ORDER BY indexname;

\echo === 1. Section 1 active roster ===
EXPLAIN (ANALYZE, BUFFERS)
SELECT e.id, u.student_no, u.name, e.created_at
FROM enrollments e
JOIN users u ON u.id = e.student_id
WHERE e.section_id = 1 AND e.status = 'ACTIVE'
ORDER BY e.created_at, e.id;

\echo === 2. Open sections by term and department, most enrolled first ===
EXPLAIN (ANALYZE, BUFFERS)
SELECT s.id, c.code, c.name, s.enrolled_count, s.capacity
FROM sections s
JOIN courses c ON c.id = s.course_id
WHERE s.term = '2026-FALL' AND c.dept = '数学' AND NOT c.archived
  AND s.enrolled_count < s.capacity
ORDER BY s.enrolled_count DESC, s.id
LIMIT 20;

\echo === 3. Student 2 active courses ===
EXPLAIN (ANALYZE, BUFFERS)
SELECT e.id, s.id AS section_id, c.name, e.created_at
FROM enrollments e
JOIN sections s ON s.id = e.section_id
JOIN courses c ON c.id = s.course_id
WHERE e.student_id = 2 AND e.status = 'ACTIVE'
ORDER BY e.created_at DESC, e.id DESC;
SQL
}

"${compose[@]}" up -d api
results="bench/results/$(date +%F)"
mkdir -p "$results"

psql_pg -c 'CREATE EXTENSION IF NOT EXISTS pg_stat_statements;' </dev/null
revision=''
has_version_table="$(psql_pg -Atc "SELECT to_regclass('alembic_version') IS NOT NULL" </dev/null)"
if [[ "$has_version_table" == t ]]; then
  revision="$(psql_pg -Atc 'SELECT version_num FROM alembic_version' </dev/null)"
fi
case "$revision" in
  '') alembic_api stamp 0001_initial_schema ;;
  0001_initial_schema) ;;
  0002_add_perf_indexes) alembic_api downgrade 0001_initial_schema ;;
  *)
    printf 'Unexpected Alembic revision: %s\n' "$revision" >&2
    exit 1
    ;;
esac

# A database created from SQL may have some indexes installed outside Alembic.
psql_pg -c '
DROP INDEX IF EXISTS idx_enrollments_section_status,
    idx_courses_dept_archived, idx_sections_term_hot, idx_enrollments_student_status;
' </dev/null

reset_enrollments
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
psql_pg <<'SQL'
BEGIN;

-- 500 enrollment records per seed section. Rotate student IDs between sections.
INSERT INTO enrollments (student_id, section_id, status, created_at, dropped_at)
SELECT 2 + (s.id * 7 + n - 8) % 2000, s.id,
       CASE WHEN n <= s.capacity / 2 THEN 'ACTIVE' ELSE 'DROPPED' END::enrollment_state,
       TIMESTAMPTZ '2026-08-01 00:00:00+00' + n * INTERVAL '1 minute',
       CASE WHEN n > s.capacity / 2 THEN
           TIMESTAMPTZ '2026-08-02 00:00:00+00' + n * INTERVAL '1 minute'
       END
FROM sections s
CROSS JOIN generate_series(1, 500) AS n
WHERE s.id BETWEEN 1 AND 200
ORDER BY s.id, n;

UPDATE sections s
SET enrolled_count = totals.active
FROM (
    SELECT section_id, count(*) AS active
    FROM enrollments
    WHERE status = 'ACTIVE'
    GROUP BY section_id
) totals
WHERE s.id = totals.section_id;

INSERT INTO audit_log (actor_id, section_id, action, before, after, created_at)
SELECT student_id, section_id, 'ENROLL'::audit_action, NULL::jsonb,
       '{"status":"ACTIVE"}'::jsonb, created_at
FROM enrollments
UNION ALL
SELECT student_id, section_id, 'DROP', '{"status":"ACTIVE"}', '{"status":"DROPPED"}', dropped_at
FROM enrollments
WHERE status = 'DROPPED';

COMMIT;
SQL

analyze_tables
psql_pg -c 'SELECT pg_stat_statements_reset();' </dev/null
explain_queries > "$results/explain_before.txt"
psql_pg -x > "$results/slow_queries.txt" <<'SQL'
SELECT queryid, calls, round(mean_exec_time::numeric, 3) AS mean_ms,
       round(total_exec_time::numeric, 3) AS total_ms, query
FROM pg_stat_statements
WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
ORDER BY mean_exec_time DESC, queryid
LIMIT 5;
SQL

alembic_api upgrade 0002_add_perf_indexes
analyze_tables
explain_queries > "$results/explain_after.txt"

printf 'EXPLAIN and pg_stat_statements results saved to %s\n' "$results"
