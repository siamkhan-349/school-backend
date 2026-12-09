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

# 3. Migrate + seed (18 school modules, active subscription, demo logins)
python manage.py migrate
python manage.py seed_school

# 4. Run (port 8000 = frontend VITE_API_BASE_URL default)
python manage.py runserver
```

Demo logins (from seed): `superadmin/super123` (platform super admin),
`admin/admin123` (this school's admin), `parent/parent123`. The two admins are
separate accounts — `admin` never carries `is_superuser`/`is_staff`.

Repairing an install seeded by an older version (missing module keys, no active
subscription so module locks answer "No active subscription found", or `admin`
still acting as the platform super admin):

```bash
python manage.py migrate
python manage.py ensure_platform_setup            # add --reset-passwords to set the defaults
```

This only touches the module catalogue, the subscription and the two admin
accounts — never classes, students or fee data.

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

## Public website module (`website`)

The SPA's root (`/`, `/about`, `/contact`, …) is a public, unauthenticated
site, fully editable from `/super-admin/website`. Content lives in the
`website` app (`WebsiteConfig` + singletons + repeaters); the whole site
renders from one call, `GET /public/site`.

Setup / deploy:

```bash
python manage.py migrate
python manage.py seed_school    # registers the Website module (idempotent)
python manage.py seed_website   # optional demo content
python manage.py collectstatic
python manage.py test website   # unit tests
python tools/phase13_check.py   # A-Z live check (run the server first)
```

Go-live checklist:

1. Enter SMTP (host/port/user/password/to-email) at
   `/super-admin/website?tab=contact`, then "Send test email". The contact
   form always saves to the inbox even when email fails (`emailDelivered`).
2. Enable the **Website** module in `/super-admin/modules`.
3. Set **Publish** in `/super-admin/website` (`?tab=theme`).
4. Crawl surface ships built in: `GET /sitemap.xml` + `GET /robots.txt`
   answer correctly only once the module is on **and** the site is published
   (before that robots.txt disallows all and the sitemap 404s). WhatsApp /
   Facebook link previews stay blank — the SPA phase-2 prerender (spec §12)
   is a separate task.
5. **Media must be served by the web server in production** — `DEBUG` media
   is dev-only. Make `MEDIA_ROOT/` reachable at `MEDIA_URL` (`/media/`):
   - nginx: `location /media/ { alias /path/to/school_backend/media/; }`
   - cPanel/Apache: `Alias /media/ /home/<user>/school_backend/media/` (or a
     symlink from `public_html/media`). Without this uploaded images 404.
6. `MEDIA_ROOT` must be writable by the app user; uploads are magic-byte
   checked (images ≤ 3 MB, PDF brochure ≤ 10 MB). Uploads answering
   **500** (documents, photos, website images) mean this folder is not
   writable — check it as the app user, not your SSH user:

   ```bash
   sudo -u www-data python manage.py media_doctor
   chown -R www-data:www-data school_backend/media   # then retry the upload
   ```

   Keep that `chown` in the deploy script: a `git pull` / rsync deploy brings
   folders back owned by root. Run `media_doctor` after every deploy.
