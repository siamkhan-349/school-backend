# School Backend (Django + DRF + PostgreSQL)

Live API for `school_frontend` (`VITE_API_MODE=live`). Ported from the coaching
backend's matching modules — coaching repo untouched. OMR/scanning did not come
over (school has no scanner); exams are a simple name/date/class/marks/status shape.

## Setup

```bash
# 1. PostgreSQL: create database + user
psql -U postgres -c "CREATE DATABASE school_management;"

# 2. Install + configure
pip install -r requirements.txt
copy .env.example .env   # then fill DB_PASSWORD etc.

# 3. Migrate + seed (16 school modules, active subscription, demo logins)
python manage.py migrate
python manage.py seed_school

# 4. Run (port 8000 = frontend VITE_API_BASE_URL default)
python manage.py runserver
```

Demo logins (from seed): `superadmin/super123`, `admin/admin123`, `parent/parent123`.

Frontend live switch (`school_frontend/.env`):

```
VITE_API_MODE=live
VITE_API_BASE_URL=http://localhost:8000
```

## Layout vs coaching

| Kept as-is | Adapted for school | New (school-only) |
|---|---|---|
| accounts (JWT), staff, attendance, sms, events | academics meta CRUD, routine keys, student classId shape, payment statuses, salary pay, sms audience send, system/config superset, reports dashboard | `AcademicSession`, `SchoolExam` + entries, `/school/modules`, `/payments/dues`, `/parent/results` |

Wire contract = `school_frontend/src/services/index.ts`. Verify with:

```bash
$env:DB_ENGINE='sqlite'; python smoke_check.py   # 106 checks, no server needed
```

Full A-Z form/flow verification (real DB, running server) — scripts in `tools/`:

```bash
python tools/phase12_check.py   # cross-cutting: permissions, sessions, print/export feeds
python tools/phase11_check.py   # parent + teacher panels
python tools/phase10_check.py   # dashboards/reports/settings/system/modules
python tools/phase6_check.py    # fees/payments QA sandbox (64 checks)
python tools/modules_check.py   # module entitlement gates (toggles, panels, dependencies + auto-restores)
python tools/phase1_check.py    # class lifecycle E2E
python manage.py test           # 68 unit tests
```

`DB_ENGINE=sqlite` is local-verify only — production always PostgreSQL.
Legacy MySQL-only migration (`exams/0015`) has a vendor-neutral path for fresh
installs; existing MySQL data still replays the original statements.
