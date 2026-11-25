#!/usr/bin/env bash
# Restore the production data snapshot (neondb_data_only.sql) into the
# PostgreSQL database configured in this backend's .env.
#
#   bash db-dumps/restore.sh            # ask for confirmation
#   bash db-dumps/restore.sh --yes      # no prompt (scripted)
#   bash db-dumps/restore.sh --yes /tmp/other.sql
#
# The snapshot is a pg_dump --data-only --column-inserts file whose table
# blocks are already ordered parent-before-child, so foreign keys are happy
# without disabling triggers. The script:
#
#   1. TRUNCATEs every public table EXCEPT django_migrations (the target's
#      own migration bookkeeping is left alone);
#   2. imports the snapshot;
#   3. resets every sequence to max(id) so the next INSERT cannot collide;
#   4. prints row counts to verify.
#
# Run `python manage.py migrate` BEFORE this script: the tables must exist.
# Requirements: psql on PATH, PostgreSQL target (this file is not for SQLite).
set -euo pipefail

ASSUME_YES=0
SQL=""
for arg in "$@"; do
  case "$arg" in
    --yes|-y) ASSUME_YES=1 ;;
    *) SQL="$arg" ;;
  esac
done

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SQL="${SQL:-$HERE/neondb_data_only.sql}"

if [ ! -f "$SQL" ]; then
  echo "Snapshot not found: $SQL" >&2
  exit 1
fi

# .env lives next to manage.py, one level above this folder. A DATABASE_URL
# already exported in the shell wins, matching how config/settings.py loads it.
if [ -z "${DATABASE_URL:-}" ] && [ -f "$HERE/../.env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$HERE/../.env"
  set +a
fi

if [ -z "${DATABASE_URL:-}" ]; then
  echo "DATABASE_URL is not set (checked .env and the environment)." >&2
  echo "This restore needs a PostgreSQL target; set DATABASE_URL first." >&2
  exit 1
fi

command -v psql >/dev/null 2>&1 || {
  echo "psql was not found on PATH. Install the PostgreSQL client first." >&2
  exit 1
}

echo "Target database: ${DATABASE_URL%%\?*}"
echo "Snapshot       : $SQL"

if [ "$ASSUME_YES" -ne 1 ]; then
  printf 'This DELETES every row except django_migrations. Type YES to continue: '
  read -r answer
  [ "$answer" = "YES" ] || { echo "Aborted."; exit 1; }
fi

echo "==> Truncating every public table (django_migrations kept)"
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -q >/dev/null <<'SQL'
DO $$
DECLARE r record;
BEGIN
  FOR r IN
    SELECT tablename FROM pg_tables
    WHERE schemaname = 'public' AND tablename <> 'django_migrations'
  LOOP
    EXECUTE format('TRUNCATE TABLE public.%I CASCADE', r.tablename);
  END LOOP;
END $$;
SQL

echo "==> Importing snapshot"
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -q -f "$SQL" >/dev/null

echo "==> Resetting sequences to max(id)"
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -q >/dev/null <<'SQL'
DO $$
DECLARE
  r record;
  m bigint;
BEGIN
  FOR r IN
    SELECT s.relname AS seq, t.relname AS tbl, a.attname AS col
    FROM pg_class s
    JOIN pg_namespace n ON n.oid = s.relnamespace
    JOIN pg_depend d
      ON d.objid = s.oid
     AND d.classid = 'pg_class'::regclass
     AND d.deptype IN ('a', 'i')
    JOIN pg_class t ON t.oid = d.refobjid
    JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = d.refobjsubid
    WHERE s.relkind = 'S' AND n.nspname = 'public'
  LOOP
    EXECUTE format('SELECT COALESCE(max(%I), 0) FROM public.%I', r.col, r.tbl) INTO m;
    PERFORM setval(format('public.%I', r.seq), GREATEST(m, 1), m > 0);
  END LOOP;
END $$;
SQL

echo "==> Verifying row counts"
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -c "
SELECT
  (SELECT count(*) FROM students_student)             AS students,
  (SELECT count(*) FROM finance_payment)              AS payments,
  (SELECT count(*) FROM attendance_studentattendance) AS attendance,
  (SELECT count(*) FROM accounts_user)                AS users,
  (SELECT count(*) FROM django_migrations)            AS migrations;"

echo
echo "Done. Restart the app so it picks up the new rows, e.g.:"
echo "  sudo systemctl restart gunicorn"
