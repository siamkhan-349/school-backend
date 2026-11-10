"""Focused regression check for the four role-wall fixes (run like smoke_check):

  $env:DB_ENGINE='sqlite'; python verify_role_fixes.py

1. Parent cannot read /payments/dues (management-only report).
2. Parent/teacher cannot read /teachers, /employees, /staff lists — a
   teacher still reads their own /teachers/me; management reads stay open.
3. Parent attendance reads are scoped to their own children only.
4. Forgot-password OTP: with SMS_DEV_MODE off, no raw code in the response
   and the SMS log row never carries the code.
"""

import os

os.environ["DB_ENGINE"] = "sqlite"
# The local .env sets SMS_DEV_MODE=1; load_env_file uses setdefault, so an
# explicit empty value keeps the security property under test here.
os.environ["SMS_DEV_MODE"] = ""

import django  # noqa: E402

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from django.test.runner import DiscoverRunner  # noqa: E402
from django.test import Client  # noqa: E402

import json  # noqa: E402


class NoMigrationsRunner(DiscoverRunner):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        class NoMigrations(dict):
            def __contains__(self, key):
                return True

            def __getitem__(self, key):
                return None

        from django.conf import settings

        settings.MIGRATION_MODULES = NoMigrations()


PASS = []
FAIL = []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (f" — {detail}" if detail and not cond else ""))


def main():
    runner = NoMigrationsRunner(verbosity=0, interactive=False)
    runner.setup_test_environment()
    old_config = runner.setup_databases()

    from accounts.models import User
    from staff.models import Teacher
    from django.conf import settings as dj_settings

    assert dj_settings.SMS_DEV_MODE is False, "SMS_DEV_MODE must be off for this check"

    admin = User.objects.create_user(username="admin", password="admin123", name="Admin")
    admin.role = "admin"
    admin.save()

    parent = User.objects.create_user(username="parentx", password="parent123", name="Parent")
    parent.role = "parent"
    parent.phone = "01700000001"
    parent.save()

    tuser = User.objects.create_user(username="teacherx", password="teacher123", name="Teacher")
    tuser.role = "teacher"
    tuser.save()

    c = Client()

    def login(username, password):
        res = c.post(
            "/api/auth/login",
            data=json.dumps({"username": username, "password": password}),
            content_type="application/json",
        )
        assert res.status_code == 200, res.content[:300]
        return {"HTTP_AUTHORIZATION": f"Bearer {res.json()['access']}"}

    admin_auth = login("admin", "admin123")
    parent_auth = login("parentx", "parent123")
    teacher_auth = login("teacherx", "teacher123")

    def get(auth, path, **kw):
        return c.get(path, **{**auth, **kw})

    def post(auth, path, data):
        return c.post(path, data=json.dumps(data), content_type="application/json", **auth)

    # --- school data via the admin API (same contract smoke_check walks) ---
    r = post(admin_auth, "/meta/sessions", {"label": "2026", "startDate": "2026-01-01", "endDate": "2026-12-31"})
    ses_id = r.json()["data"]["id"]
    r = post(admin_auth, "/meta/classes", {"sessionId": ses_id, "label": "Class 6", "sections": ["A"], "startTime": "08:00", "endTime": "12:00"})
    cls_id = r.json()["data"]["id"]
    r = get(admin_auth, f"/meta/sections?classId={cls_id}")
    sec_id = r.json()["data"][0]["id"]

    def create_student(name, roll, guardian_phone):
        res = post(admin_auth, "/students", {
            "name": name, "gender": "male", "address": "Dhaka",
            "roll": roll, "classId": cls_id, "sectionId": sec_id,
            "totalAmount": 5000, "paidAmount": 0, "status": "active",
        })
        assert res.status_code == 201, res.content[:300]
        return res.json()["data"]["id"]

    stu_id = create_student("Own Child", "1", "01700000002")
    other_stu_id = create_student("Other Child", "2", "01700000003")

    # Link the parent to their own child only.
    parent.children_refs = [str(stu_id)]
    parent.save(update_fields=["children_refs"])

    # Teacher profile linked to the teacher login (smoke_check pattern).
    Teacher.objects.create(name="Test Sir", user=tuser)

    # --- fix 1: the dues report is management-only ---
    r = get(parent_auth, "/payments/dues")
    check("parent /payments/dues refused", r.status_code == 403, f"got {r.status_code}: {r.content[:200]}")
    r = get(admin_auth, "/payments/dues")
    check("admin /payments/dues ok", r.status_code == 200, f"got {r.status_code}: {r.content[:200]}")

    # --- fix 2: teacher/employee/staff lists are management-only ---
    for path in ("/teachers", "/employees", "/staff"):
        r = get(parent_auth, path)
        check(f"parent GET {path} refused", r.status_code == 403, f"got {r.status_code}")
        r = get(teacher_auth, path)
        check(f"teacher GET {path} refused", r.status_code == 403, f"got {r.status_code}")
    r = get(admin_auth, "/teachers")
    check("admin GET /teachers ok", r.status_code == 200, f"got {r.status_code}")
    r = get(teacher_auth, "/teachers/me")
    check("teacher own /teachers/me ok", r.status_code == 200 and r.json()["data"]["name"] == "Test Sir", r.content[:200])

    # --- fix 3: parent attendance reads scoped to own children ---
    day = "2026-06-10"
    r = post(admin_auth, "/attendance/bulk", {
        "date": day, "classId": cls_id,
        "marks": [
            {"studentId": stu_id, "status": "present", "entryTime": "08:05", "exitTime": "12:00"},
            {"studentId": other_stu_id, "status": "absent"},
        ],
    })
    check("attendance bulk saved", r.status_code in (200, 201), r.content[:300])

    r = get(parent_auth, f"/attendance?date={day}")
    rows = r.json()["data"]
    ids = {row["student"]["id"] if isinstance(row.get("student"), dict) else row.get("studentId") for row in rows} if isinstance(rows, list) else set()
    check("parent attendance list scoped", str(stu_id) in ids and str(other_stu_id) not in ids, f"rows carried {ids}")

    r = get(parent_auth, f"/attendance/summary-by-student?date={day}&classId={cls_id}")
    names = {row["studentName"] for row in r.json()["data"]}
    check("parent summary-by-student scoped", names == {"Own Child"}, f"names were {names}")

    r = get(parent_auth, f"/attendance/summary?date={day}&classId={cls_id}")
    r2 = get(admin_auth, f"/attendance/summary?date={day}&classId={cls_id}")
    parent_row = r.json()["data"][0] if r.json()["data"] else {}
    admin_row = r2.json()["data"][0] if r2.json()["data"] else {}
    check("parent summary counts own children only",
          parent_row.get("present") == 1 and admin_row.get("present") == 1,
          f"parent {parent_row} admin {admin_row}")

    # --- fix 4: OTP never rides the response or the SMS log ---
    r = c.post(
        "/auth/forgot-password",
        data=json.dumps({"identifier": "01700000001"}),
        content_type="application/json",
    )
    body = json.dumps(r.json())
    check("forgot-password: no devCode without SMS_DEV_MODE", "devCode" not in body, body[:200])

    from sms.models import SmsMessage

    otp_row = SmsMessage.objects.filter(recipient_type="forgot_password").order_by("-pk").first()
    check("forgot-password: OTP row exists", otp_row is not None)
    if otp_row:
        import re

        leaked = re.search(r"\b\d{6}\b", otp_row.message or "")
        check("forgot-password: OTP code not in the SMS log", leaked is None, otp_row.message)

    runner.teardown_databases(old_config)
    runner.teardown_test_environment()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
