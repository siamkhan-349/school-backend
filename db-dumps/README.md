# Production data snapshot

`neondb_data_only.sql` is a **data-only** dump of the live Neon database
(`neondb`, branch `production`) that the deployed backend uses.

| | |
|---|---|
| Taken | 2026-11-25 |
| Source | `ep-raspy-union-a155vbe7` (Neon, PostgreSQL 18.7) |
| Size | ~5.6 MB |
| Contents | 17,184 `INSERT INTO` statements across 79 tables + 78 `setval()` calls |
| DDL | none — no `CREATE TABLE`, `ALTER`, indexes or constraints |
| Ordering | table blocks are sorted parent-before-child, so the 87 foreign keys hold during import |
| Excluded | `django_migrations` (the target keeps its own migration bookkeeping) |
| Verified | imported into a freshly migrated PostgreSQL 18: every table's row count matched the live DB, `admin` / `admin123` logged in, `/public/site` returned the site |

It is the whole school: students, classes, sections, sessions, subjects,
attendance, fees, payments, salary, exams, results, routines, events, users,
and the public-website content.

## Use it on the VPS

```bash
cd /path/to/school_backend
git pull                      # brings this folder
bash db-dumps/restore.sh      # checks the tables, then truncate + import
```

`python manage.py migrate` is **not** required when the tables already exist:
the script checks every table the snapshot writes and stops with a list of
what is missing. Run `migrate` only if that check fails.

`restore.sh` reads `DATABASE_URL` from `school_backend/.env`, truncates every
`public` table **except `django_migrations`**, imports the snapshot, resets
every sequence to `max(id)`, and prints a row-count check. Add `--yes` to skip
the prompt. Truncate, import and sequence reset run in **one transaction**, so
a failed load rolls back and leaves the database exactly as it was.

Requirements:

- **PostgreSQL target.** This SQL will not load into SQLite. Production must
  use Postgres anyway (`DATABASE_URL` in `.env`).
- `psql` on `PATH` (client 13+; the PG18-only `\restrict` lines were removed
  so older clients accept the file).

Expected result after import:

```
 students | payments | attendance | users | migrations
----------+----------+------------+-------+------------
      182 |     1594 |       4529 |     7 |        240
```

Then restart the app (`sudo systemctl restart gunicorn`, or the supervisor
program name) and log in with `admin` / `admin123`.

## Why the extra steps

| Step | Why it is needed |
|---|---|
| table check | The snapshot has no `CREATE TABLE`. If the target is missing a table the script stops before touching anything. `migrate` only matters in that case. |
| truncate all but `django_migrations` | Rows carry their primary keys, so they collide with anything already there. Keeping `django_migrations` stops the next `migrate` from replaying every migration. |
| one transaction | A missing column or any other error rolls the whole load back — the old rows are not lost half-way. |
| reset sequences | The source database has one sequence that pg_dump did not dump (`token_blacklist_outstandingtoken_id_seq`), which makes the first login fail with a duplicate-key error. Resetting every sequence removes that class of bug. |
| parent-before-child order | Django's FKs are immediate, not deferrable. Alphabetical order (plain `pg_dump`) inserts `academics_routine` before `academics_subject` and aborts. |

## If the import fails

| Error | Fix |
|---|---|
| `Missing tables: ...` | The target schema is older than the snapshot. Run `python manage.py migrate`, then retry. |
| `column "..." does not exist` | Same cause — the schema is behind. The load rolled back; run `python manage.py migrate` and retry. |
| `duplicate key value violates unique constraint` | Should not happen: the script truncates and resets sequences. If it does, send the table name. |
| `unrecognized configuration parameter` | Very old client; use the `psql` bundled with PostgreSQL 13+. |
| `permission denied for table ...` | The DB user is not the owner; use the same role the app uses. |

## ⚠️ This file contains personal data

Real student/guardian names, phone numbers, and password hashes are inside.
Keep the repository private. Once the VPS is seeded, delete the file and
commit the removal — it does not need to live in git after that:

```bash
git rm db-dumps/neondb_data_only.sql
git commit -m "chore: drop the one-off data snapshot after seeding"
git push
```
