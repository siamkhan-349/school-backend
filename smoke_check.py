"""End-to-end smoke check for school_backend (sqlite, migrations bypassed).

Creates tables straight from the models (no legacy migration chain) and walks
the whole school-frontend contract: every endpoint in services/index.ts.
Run:  $env:DB_ENGINE='sqlite'; python smoke_check.py
"""

import os

os.environ["DB_ENGINE"] = "sqlite"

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
    from staff.models import Employee, Teacher

    admin = User.objects.create_user(username="admin", password="admin123", name="Admin")
    admin.role = "admin"
    admin.save()

    c = Client()
    res = c.post(
        "/api/auth/login",
        data=json.dumps({"username": "admin", "password": "admin123"}),
        content_type="application/json",
    )
    check("auth login", res.status_code == 200, res.content[:200])
    token = res.json()["access"]
    auth = {"HTTP_AUTHORIZATION": f"Bearer {token}"}

    def get(path, **kw):
        return c.get(path, **{**auth, **kw})

    def post(path, data):
        return c.post(path, data=json.dumps(data), content_type="application/json", **auth)

    def patch(path, data):
        return c.patch(path, data=json.dumps(data), content_type="application/json", **auth)

    def delete(path):
        return c.delete(path, **auth)

    # platform
    r = get("/school/modules")
    check("school/modules", r.status_code == 200 and "modules" in r.json()["data"], r.content[:150])
    r = get("/system/config")
    check("system/config get", r.status_code == 200 and "schoolName" in r.json()["data"], r.content[:150])
    r = patch("/system/config", {"schoolName": "Test High School", "phone": "01xxx"})
    check("system/config patch", r.status_code == 200 and r.json()["data"]["schoolName"] == "Test High School", r.content[:200])

    # meta
    r = post("/meta/sessions", {"label": "2026", "startDate": "2026-01-01", "endDate": "2026-12-31"})
    check("sessions create", r.status_code == 201, r.content[:200])
    ses_id = r.json()["data"]["id"]
    r = post("/meta/classes", {"sessionId": ses_id, "label": "Class 6"})
    check("classes create", r.status_code == 201 and r.json()["data"]["sessionId"] == ses_id, r.content[:200])
    cls_id = r.json()["data"]["id"]
    r = get("/meta/classes")
    check("classes list", r.status_code == 200 and isinstance(r.json()["data"], list), r.content[:150])
    r = post("/meta/sections", {"classId": cls_id, "label": "A"})
    check("sections create", r.status_code == 201, r.content[:200])
    sec_id = r.json()["data"]["id"]
    r = get(f"/meta/sections?classId={cls_id}")
    check("sections filter", r.status_code == 200 and len(r.json()["data"]) == 1, r.content[:200])
    r = post("/meta/subjects", {"classId": cls_id, "label": "Math"})
    check("subjects create", r.status_code == 201 and r.json()["data"]["classId"] == cls_id, r.content[:200])
    r = get(f"/meta/subjects?classId={cls_id}")
    check("subjects filter", r.status_code == 200, r.content[:150])

    # students
    r = post("/students", {"name": "Rahim", "gender": "male", "phone": "01", "address": "Dhaka",
                           "roll": "1", "classId": cls_id, "sectionId": sec_id,
                           "totalAmount": 5000, "paidAmount": 0, "status": "active"})
    check("students create", r.status_code == 201, r.content[:300])
    stu = r.json()["data"]
    check("students shape", stu.get("classId") == cls_id and stu.get("dueAmount") == 5000, json.dumps(stu)[:300])
    stu_id = stu["id"]
    r = get(f"/students?classId={cls_id}&sectionId={sec_id}")
    d = r.json()["data"]
    check("students paginated", r.status_code == 200 and "items" in d and "pagination" in d, r.content[:200])
    r = patch(f"/students/{stu_id}", {"phone": "02"})
    check("students patch", r.status_code == 200 and r.json()["data"]["phone"] == "02", r.content[:200])
    r = get(f"/students/{stu_id}/payments")
    check("students payments", r.status_code == 200 and r.json()["data"] == [], r.content[:150])

    # teachers
    r = post("/teachers", {"name": "Karim Sir", "phone": "03", "designation": "Senior", "joiningDate": "2024-01-01"})
    check("teachers create", r.status_code == 201, r.content[:300])
    t = r.json()["data"]
    tch_pid = t["id"]
    check("teachers shape", t.get("joiningDate") == "2024-01-01", json.dumps(t)[:200])
    r = get("/teachers")
    check("teachers paginated", "items" in r.json()["data"], r.content[:150])
    r = patch(f"/teachers/{tch_pid}", {"phone": "04"})
    check("teachers patch", r.status_code == 200, r.content[:200])

    # routine
    r = post("/routines", {"classId": cls_id, "sectionId": sec_id, "subjectLabel": "Math",
                           "teacherId": tch_pid, "room": "101", "day": "Sat",
                           "startTime": "09:00 AM", "endTime": "10:00 AM"})
    check("routines create", r.status_code == 201, r.content[:300])
    rtn = r.json()["data"]
    check("routines shape", rtn.get("classId") == cls_id and rtn.get("subjectLabel") == "Math"
          and rtn.get("teacherName") == "Karim Sir", json.dumps(rtn)[:300])
    r = get(f"/routines?classId={cls_id}&sectionId={sec_id}")
    check("routines filter", r.status_code == 200 and len(r.json()["data"]) == 1, r.content[:200])

    # attendance
    r = get(f"/attendance?date=2026-10-07&classId={cls_id}&sectionId={sec_id}")
    check("attendance roster", r.status_code == 200 and r.json()["data"][0]["studentId"] == stu_id, r.content[:200])
    r = post("/attendance/bulk", {"date": "2026-10-07", "classId": cls_id, "sectionId": sec_id,
                                  "marks": [{"studentId": stu_id, "status": "present"}]})
    check("attendance bulk", r.status_code in (200, 201) and r.json()["data"]["saved"] == 1, r.content[:200])
    r = get(f"/attendance/summary?classId={cls_id}")
    check("attendance summary", r.status_code == 200 and r.json()["data"][0]["present"] == 1, r.content[:200])

    # staff attendance
    r = get("/staff-attendance?date=2026-10-07")
    check("staff roster", r.status_code == 200 and r.json()["data"][0]["teacherId"] == tch_pid, r.content[:200])
    r = post("/staff-attendance/bulk", {"date": "2026-10-07", "marks": [{"teacherId": tch_pid, "status": "late"}]})
    check("staff bulk", r.json()["data"]["saved"] == 1, r.content[:200])

    # exams + entries
    r = post("/results", {"name": "1st Term", "examDate": "2026-10-01", "classId": cls_id,
                          "sectionId": sec_id, "fullMarks": 100, "passMarks": 33})
    check("results create", r.status_code == 201, r.content[:300])
    ex = r.json()["data"]
    check("results shape", ex.get("name") == "1st Term" and ex.get("classId") == cls_id, json.dumps(ex)[:200])
    ex_id = ex["id"]
    r = get("/results")
    check("results paginated", "items" in r.json()["data"], r.content[:150])
    r = get(f"/results/{ex_id}/entries")
    e0 = r.json()["data"]
    check("entries roster", r.status_code == 200 and e0[0]["studentId"] == stu_id and e0[0]["entered"] is False, r.content[:300])
    r = post(f"/results/{ex_id}/entries", {"entries": [{"studentId": stu_id, "marksObtained": 85}]})
    check("entries save", r.json()["data"]["saved"] == 1, r.content[:200])
    r = get(f"/results/{ex_id}/entries")
    check("entries grade", r.json()["data"][0]["grade"] == "A+", r.content[:200])
    r = patch(f"/results/{ex_id}", {"status": "published"})
    check("results publish", r.json()["data"]["status"] == "published", r.content[:200])

    # payments
    r = post("/payments", {"studentId": stu_id, "feeType": "tuition", "amount": 2000,
                           "discount": 0, "paid": 2000, "paymentDate": "2026-10-07"})
    check("payments collect", r.status_code == 201 and r.json()["data"]["status"] == "paid", r.content[:300])
    pay_id = r.json()["data"]["id"]
    r = get("/payments")
    check("payments paginated", "items" in r.json()["data"], r.content[:150])
    r = get("/payments/dues")
    check("payments dues", r.status_code == 200 and r.json()["data"][0]["id"] == stu_id, r.content[:300])
    r = get(f"/payments/{pay_id}")
    check("payments receipt", r.status_code == 200 and r.json()["data"]["receiptNumber"], r.content[:200])
    r = get(f"/students/{stu_id}/payments")
    check("student payments filled", len(r.json()["data"]) == 1, r.content[:200])

    # payroll + leaves
    teacher = Teacher.objects.filter(public_id=tch_pid).first()
    Employee.objects.create(name="Karim Sir", phone="03", type="teacher", teacher=teacher)
    r = post("/salary", {"teacherId": tch_pid, "month": 10, "year": 2026, "basic": 20000,
                         "allowance": 2000, "deduction": 500})
    check("salary generate", r.status_code == 201 and r.json()["data"]["net"] == 21500, r.content[:300])
    sal_id = r.json()["data"]["id"]
    r = post(f"/salary/{sal_id}/pay", {})
    check("salary pay", r.json()["data"]["status"] == "paid", r.content[:200])
    r = post("/leaves", {"teacherId": tch_pid, "type": "casual", "startDate": "2026-10-10",
                         "endDate": "2026-10-11", "note": "family"})
    check("leaves create", r.status_code == 201, r.content[:300])
    lv_id = r.json()["data"]["id"]
    r = patch(f"/leaves/{lv_id}", {"status": "approved"})
    check("leaves approve", r.json()["data"]["status"] == "approved", r.content[:200])

    # sms
    r = post("/sms/templates", {"name": "Notice", "type": "others", "body": "Hello {{studentName}}"})
    check("sms template", r.status_code == 201, r.content[:200])
    tpl_id = r.json()["data"]["id"]
    r = post("/sms/send", {"templateId": tpl_id, "audience": "guardians", "classId": cls_id})
    check("sms send", r.status_code == 200 and r.json()["data"]["sent"] >= 0, r.content[:300])
    r = get("/sms/messages")
    check("sms logs", r.status_code == 200, r.content[:150])

    # events
    r = post("/events", {"title": "Sports Day", "description": "Annual", "eventDate": "2026-12-01",
                         "type": "event", "audience": "all"})
    check("events create", r.status_code == 201, r.content[:200])
    ev_id = r.json()["data"]["id"]
    r = patch(f"/events/{ev_id}", {"status": "published"})
    check("events status", r.json()["data"]["status"] == "published", r.content[:200])

    # reports + parent
    r = get("/reports/overview")
    d = r.json()["data"]
    check("reports overview", r.status_code == 200 and d["totalStudents"] == 1 and d["duesAmount"] == 3000, json.dumps(d)[:200])
    r = get(f"/parent/results?studentId={stu_id}")
    check("parent results", r.status_code == 200 and r.json()["data"][0]["marksObtained"] == 85, r.content[:300])
    r = get("/parent/children")
    check("parent children", r.status_code == 200, r.content[:150])
    r = get("/parent/fees")
    check("parent fees", r.status_code == 200, r.content[:150])

    runner.teardown_databases(old_config)
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED:", FAIL)
        raise SystemExit(1)


main()
