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
    from academics.models import Subject
    from staff.models import Employee, Teacher, TeacherSubject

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

    def put(path, data):
        return c.put(path, data=json.dumps(data), content_type="application/json", **auth)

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
    r = post("/meta/classes", {"sessionId": ses_id, "label": "Class 6", "sections": ["A", "B"], "departments": ["Science", "Arts"], "startTime": "08:00", "endTime": "12:00"})
    # Classes are global (one "Class 6" for every session) — a stray sessionId
    # is accepted but never bound, so the response carries "".
    check("classes create", r.status_code == 201 and r.json()["data"]["label"] == "Class 6", r.content[:200])
    cls_id = r.json()["data"]["id"]
    cls_has_depts = r.json()["data"]["hasDepartments"]
    check("classes order auto-append", r.json()["data"]["sortOrder"] == 1, r.content[:200])
    check("classes hours from create", r.json()["data"]["startTime"] == "08:00"
          and r.json()["data"]["endTime"] == "12:00", r.content[:200])
    r = get(f"/meta/sections?classId={cls_id}")
    labels = [s["label"] for s in r.json()["data"]]
    check("class sections from create", r.status_code == 200 and labels == ["A", "B"], r.content[:200])
    sec_id = next(s["id"] for s in r.json()["data"] if s["label"] == "A")
    r = get(f"/meta/departments?classId={cls_id}")
    labels = sorted(d["label"] for d in r.json()["data"])
    check("class departments from create", r.status_code == 200 and labels == ["Arts", "Science"] and cls_has_depts is True, r.content[:200])
    r = post("/meta/classes", {"label": "Class 7", "sortOrder": 5})
    check("classes explicit sortOrder", r.status_code == 201 and r.json()["data"]["sortOrder"] == 5, r.content[:200])
    cls7_id = r.json()["data"]["id"]
    r = put(f"/meta/classes/{cls_id}", {"sortOrder": 9})
    check("classes sortOrder update", r.status_code == 200 and r.json()["data"]["sortOrder"] == 9, r.content[:200])
    r = get("/meta/classes")
    labels = [c["label"] for c in r.json()["data"]]
    check("classes list ordered", r.status_code == 200 and labels == ["Class 7", "Class 6"], r.content[:200])
    r = post("/meta/classes", {"label": "Class 8", "sortOrder": "x"})
    check("classes bad sortOrder refused", r.status_code == 400, r.content[:200])
    r = post("/meta/classes", {"label": "Class 8", "sortOrder": 1})
    check("classes insert at picked order", r.status_code == 201 and r.json()["data"]["sortOrder"] == 1, r.content[:200])
    cls8_id = r.json()["data"]["id"]
    r = get("/meta/classes")
    labels = [c["label"] for c in r.json()["data"]]
    check("classes inserted shifts others", labels == ["Class 8", "Class 7", "Class 6"], r.content[:200])
    r = post(f"/meta/classes/{cls_id}", {"direction": "up"})
    check("classes move up", r.status_code == 200 and r.json()["data"]["label"] == "Class 6", r.content[:200])
    r = get("/meta/classes")
    labels = [c["label"] for c in r.json()["data"]]
    check("classes moved order", labels == ["Class 8", "Class 6", "Class 7"], r.content[:200])
    r = post(f"/meta/classes/{cls8_id}", {"direction": "up"})
    check("classes move edge ok", r.status_code == 200 and r.json()["message"] == "Already at the top", r.content[:200])
    r = post(f"/meta/classes/{cls7_id}", {"direction": "sideways"})
    check("classes move bad direction refused", r.status_code == 400, r.content[:200])
    r = post("/meta/classes/reorder", {"ids": [cls8_id, cls7_id, cls_id]})
    check("classes reorder", r.status_code == 200, r.content[:200])
    r = get("/meta/classes")
    labels = [c["label"] for c in r.json()["data"]]
    check("classes reorder applied", labels == ["Class 8", "Class 7", "Class 6"], r.content[:200])
    r = post("/meta/classes/reorder", {"ids": ["cls_missing"]})
    check("classes reorder bad id refused", r.status_code == 404, r.content[:200])
    r = post("/meta/classes/reorder", {"ids": "nope"})
    check("classes reorder bad payload refused", r.status_code == 400, r.content[:200])
    r = put(f"/meta/classes/{cls_id}", {"startTime": "08:00", "endTime": "12:40"})
    check("classes hours saved", r.status_code == 200 and r.json()["data"]["startTime"] == "08:00"
          and r.json()["data"]["endTime"] == "12:40", r.content[:200])
    r = put(f"/meta/classes/{cls_id}", {"startTime": "12:00", "endTime": "08:00"})
    check("classes hours bad order refused", r.status_code == 400, r.content[:200])
    from academics.models import Unit as _Unit
    from attendance.holidays import (
        class_late_threshold,
        class_times,
        late_threshold as _late_threshold,
        school_times as _school_times,
    )
    _cls = _Unit.objects.get(public_id=cls_id)
    check("class hours drive attendance timing", class_late_threshold(_cls) == "08:00"
          and class_times(_cls) == ("08:00", "12:40"), repr(class_times(_cls)))
    _plain = _Unit.objects.get(public_id=cls7_id)
    check("class timing falls back to school", class_times(_plain) == _school_times()
          and class_late_threshold(_plain) == _late_threshold(), repr(class_times(_plain)))
    r = get("/meta/classes")
    check("classes list", r.status_code == 200 and isinstance(r.json()["data"], list), r.content[:150])
    r = post("/meta/sections", {"classId": cls_id, "label": "E"})
    check("sections create", r.status_code == 201, r.content[:200])
    r = get(f"/meta/sections?classId={cls_id}")
    check("sections filter", r.status_code == 200 and len(r.json()["data"]) == 3, r.content[:200])
    r = post("/meta/subjects", {"classId": cls_id, "label": "Math"})
    check("subjects create", r.status_code == 201 and r.json()["data"]["classId"] == cls_id, r.content[:200])
    r = get(f"/meta/subjects?classId={cls_id}")
    check("subjects filter", r.status_code == 200, r.content[:150])

    # students
    r = post("/students", {"name": "Rahim", "gender": "male", "address": "Dhaka",
                           "roll": "1", "classId": cls_id, "sectionId": sec_id,
                           "totalAmount": 5000, "paidAmount": 0, "status": "active"})
    check("students create", r.status_code == 201, r.content[:300])
    stu = r.json()["data"]
    check("students shape", stu.get("classId") == cls_id and stu.get("dueAmount") == 5000, json.dumps(stu)[:300])
    stu_id = stu["id"]
    r = get(f"/students?classId={cls_id}&sectionId={sec_id}")
    d = r.json()["data"]
    check("students paginated", r.status_code == 200 and "items" in d and "pagination" in d, r.content[:200])
    r = patch(f"/students/{stu_id}", {"address": "Chattogram"})
    check("students patch", r.status_code == 200 and r.json()["data"]["address"] == "Chattogram", r.content[:200])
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
                           "startTime": "07:30 AM", "endTime": "08:15 AM"})
    check("routines before class start refused", r.status_code == 400 and "Class starts" in r.json()["message"], r.content[:300])
    r = post("/routines", {"classId": cls_id, "sectionId": sec_id, "subjectLabel": "Math",
                           "teacherId": tch_pid, "room": "101", "day": "Sat",
                           "startTime": "09:00 AM", "endTime": "10:00 AM"})
    check("routines create", r.status_code == 201, r.content[:300])
    # Multi-day create fans out — the response is always a list now.
    rtn = r.json()["data"][0]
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

    # exams + entries (per-subject rows: subjects + config in one call)
    r = post("/results", {"name": "1st Term", "examDate": "2026-10-01", "classId": cls_id,
                          "sectionId": sec_id,
                          "subjects": [{"name": "Math", "fullMarks": 100, "passMarks": 33}]})
    check("results create", r.status_code == 201, r.content[:300])
    ex = r.json()["data"]
    check("results shape", ex.get("name") == "1st Term" and ex.get("classId") == cls_id
          and ex["subjects"][0]["name"] == "Math" and ex["subjects"][0]["configured"] is True,
          json.dumps(ex)[:300])
    ex_id = ex["id"]
    ex_sub_id = ex["subjects"][0]["id"]
    r = get("/results")
    check("results paginated", "items" in r.json()["data"], r.content[:150])
    r = get(f"/results/{ex_id}/entries")
    e0 = r.json()["data"]
    check("entries roster", r.status_code == 200 and e0[0]["studentId"] == stu_id
          and e0[0]["subjects"][0]["entered"] is False, r.content[:300])
    r = post(f"/results/{ex_id}/entries",
             {"entries": [{"studentId": stu_id, "marks": [{"subjectId": ex_sub_id, "total": 85}]}]})
    check("entries save", r.json()["data"]["saved"] == 1, r.content[:200])
    r = get(f"/results/{ex_id}/entries")
    check("entries total", r.json()["data"][0]["subjects"][0]["total"] == 85, r.content[:200])
    r = get(f"/results/{ex_id}/results")
    rows = r.json()["data"]["rows"]
    check("computed results", r.status_code == 200 and rows[0]["grade"] == "A+" and rows[0]["passed"] is True,
          r.content[:300])
    r = patch(f"/results/{ex_id}", {"status": "published"})
    check("results publish", r.json()["data"]["status"] == "published", r.content[:200])

    # separate pass: each part decides on its own; a high total cannot rescue
    # a failed part, and no extra total bar is enforced.
    r = post("/results", {"name": "Separate Pass Test", "examDate": "2026-09-30",
                          "classId": cls_id, "sectionId": sec_id,
                          "subjects": [{"name": "Math", "fullMarks": 100, "passMarks": 33,
                                        "cqFull": 70, "cqPass": 23, "mcqFull": 30, "mcqPass": 10,
                                        "passRule": "separate"}]})
    sp_exam = r.json()["data"]
    sp_id = sp_exam["id"]
    sp_sub_id = sp_exam["subjects"][0]["id"]
    post(f"/results/{sp_id}/entries",
         {"entries": [{"studentId": stu_id, "marks": [{"subjectId": sp_sub_id, "cq": 22, "mcq": 30}]}]})
    r = get(f"/results/{sp_id}/results")
    sp_row = r.json()["data"]["rows"][0]
    check("separate pass fails a failed part despite high total",
          sp_row["subjects"][0]["passed"] is False and sp_row["passed"] is False,
          json.dumps(sp_row)[:300])
    post(f"/results/{sp_id}/entries",
         {"entries": [{"studentId": stu_id, "marks": [{"subjectId": sp_sub_id, "cq": 23, "mcq": 10}]}]})
    r = get(f"/results/{sp_id}/results")
    sp_row = r.json()["data"]["rows"][0]
    check("separate pass needs only the part bars",
          sp_row["subjects"][0]["passed"] is True and sp_row["passed"] is True,
          json.dumps(sp_row)[:300])

    # teacher-entry mode: admin makes the shell, each subject's teacher fills it
    r = patch("/system/config", {"examEntryMode": "teacher"})
    check("entry mode admin refused", r.status_code == 403, r.content[:200])
    superadmin = User.objects.create_user(username="super", password="super123", name="Super")
    superadmin.role = User.Role.SUPERADMIN
    superadmin.is_superuser = True
    superadmin.save()
    sc = Client()
    res = sc.post("/api/auth/login", data=json.dumps({"username": "super", "password": "super123"}),
                  content_type="application/json")
    strauth = {"HTTP_AUTHORIZATION": f"Bearer {res.json()['access']}"}
    r = sc.patch("/system/config", data=json.dumps({"examEntryMode": "teacher"}),
                 content_type="application/json", **strauth)
    check("entry mode toggle", r.status_code == 200 and r.json()["data"]["examEntryMode"] == "teacher",
          r.content[:200])

    teacher_row = Teacher.objects.filter(public_id=tch_pid).first()
    subj_row = Subject.objects.filter(unit__public_id=cls_id, label="Math").first()
    TeacherSubject.objects.create(teacher=teacher_row, subject=subj_row)
    account = User.objects.create_user(username="karim", password="karim123", name="Karim")
    account.role = User.Role.TEACHER
    account.save()
    teacher_row.user = account
    teacher_row.save()

    r = post("/results", {"name": "Model Test", "examDate": "2026-10-05", "classId": cls_id,
                          "sectionId": sec_id})
    shell = r.json()["data"]
    check("shell create", r.status_code == 201 and shell["subjects"][0]["name"] == "Math"
          and shell["subjects"][0]["configured"] is False, r.content[:300])
    sh_id = shell["id"]
    sh_sub_id = shell["subjects"][0]["id"]
    check("shell teacher link", shell["subjects"][0]["teacherName"] == "Karim Sir",
          json.dumps(shell)[:300])
    r = patch(f"/results/{sh_id}", {"status": "published"})
    check("pending blocks publish", r.status_code == 400 and "incomplete" in r.json()["message"],
          r.content[:300])
    r = patch(f"/results/{sh_id}/subjects/{sh_sub_id}",
              {"fullMarks": 100, "passMarks": 33, "cqFull": 30, "cqPass": 10,
               "mcqFull": 70, "mcqPass": 23, "passRule": "combine"})
    check("admin fills pending subject", r.status_code == 200 and r.json()["data"]["configured"] is True,
          r.content[:300])

    tc = Client()
    res = tc.post("/api/auth/login", data=json.dumps({"username": "karim", "password": "karim123"}),
                  content_type="application/json")
    tauth = {"HTTP_AUTHORIZATION": f"Bearer {res.json()['access']}"}
    r = tc.get("/teacher-exams", **tauth)
    check("teacher exams list", r.status_code == 200 and r.json()["data"][0]["id"] == sh_id, r.content[:300])
    r = tc.get("/teacher-exams/summary", **tauth)
    d = r.json()["data"]
    sh_item = next((i for i in d["items"] if i["examId"] == sh_id), None)
    check("teacher summary marks pending", r.status_code == 200 and sh_item is not None
          and sh_item["setupSubjects"] == 0 and sh_item["marksSubjects"] == 1,
          json.dumps(d)[:300])
    r = tc.get(f"/teacher-exams/{sh_id}", **tauth)
    check("teacher exam detail", r.status_code == 200
          and r.json()["data"]["students"][0]["studentId"] == stu_id, r.content[:300])
    r = tc.patch(f"/teacher-exams/{sh_id}/subjects/{sh_sub_id}",
                 data=json.dumps({"fullMarks": 100, "passMarks": 33, "cqFull": 70, "cqPass": 23,
                                  "mcqFull": 30, "mcqPass": 10, "passRule": "separate"}),
                 content_type="application/json", **tauth)
    check("teacher subject fill", r.status_code == 200 and r.json()["data"]["configured"] is True,
          r.content[:300])
    r = tc.patch(f"/teacher-exams/{sh_id}/subjects/{sh_sub_id}",
                 data=json.dumps({"fullMarks": 0}), content_type="application/json", **tauth)
    check("teacher bad config refused", r.status_code == 400, r.content[:200])
    r = tc.post(f"/teacher-exams/{sh_id}/marks",
                data=json.dumps({"subjectId": sh_sub_id,
                                 "marks": [{"studentId": stu_id, "cq": 60, "mcq": 25}]}),
                content_type="application/json", **tauth)
    check("teacher marks save", r.status_code == 200 and r.json()["data"]["saved"] == 1, r.content[:300])
    r = tc.get(f"/teacher-exams/{sh_id}", **tauth)
    check("teacher marks visible",
          r.json()["data"]["students"][0]["marks"][sh_sub_id]["total"] == 85, r.content[:300])
    r = tc.get("/teacher-exams/summary", **tauth)
    d = r.json()["data"]
    check("teacher summary clears when work done",
          not any(i["examId"] == sh_id for i in d["items"]), json.dumps(d)[:300])

    other = User.objects.create_user(username="other", password="other123", name="Other")
    other.role = User.Role.TEACHER
    other.save()
    other_row = Teacher.objects.create(name="Other Sir", user=other)
    oc = Client()
    res = oc.post("/api/auth/login", data=json.dumps({"username": "other", "password": "other123"}),
                  content_type="application/json")
    oauth = {"HTTP_AUTHORIZATION": f"Bearer {res.json()['access']}"}
    r = oc.get(f"/teacher-exams/{sh_id}", **oauth)
    check("teacher ownership enforced", r.status_code == 403, r.content[:200])

    r = post("/teacher-subjects", {"teacherId": other_row.public_id, "subjectId": subj_row.public_id})
    check("one teacher per subject enforced", r.status_code == 400 and "already has a teacher" in r.json()["message"],
          r.content[:300])
    r = post("/teacher-subjects", {"teacherId": teacher_row.public_id, "subjectId": subj_row.public_id})
    check("same teacher re-assign idempotent", r.status_code == 201, r.content[:200])

    r = patch(f"/results/{sh_id}", {"status": "published"})
    check("shell publish after fill", r.json()["data"]["status"] == "published", r.content[:200])
    r = tc.post(f"/teacher-exams/{sh_id}/marks",
                data=json.dumps({"subjectId": sh_sub_id,
                                 "marks": [{"studentId": stu_id, "cq": 60, "mcq": 25}]}),
                content_type="application/json", **tauth)
    check("published marks locked", r.status_code == 400, r.content[:200])
    r = patch(f"/results/{ex_id}/subjects/{ex_sub_id}", {"fullMarks": 90, "passMarks": 30})
    check("published subject locked", r.status_code == 400, r.content[:200])

    # shell create can leave subjects out; an existing shell can drop one too
    r = post("/meta/subjects", {"classId": cls_id, "label": "Physics"})
    check("second subject create", r.status_code == 201, r.content[:200])
    r = post("/results", {"name": "Excluded Subject Test", "examDate": "2026-10-02",
                          "classId": cls_id, "sectionId": sec_id,
                          "excludeSubjects": ["Physics"]})
    names = [s["name"] for s in r.json()["data"]["subjects"]]
    check("shell exclude subject", r.status_code == 201 and names == ["Math"], json.dumps(names)[:200])
    r = tc.get("/teacher-exams/summary", **tauth)
    d = r.json()["data"]
    ex_item = next((i for i in d["items"] if i["examName"] == "Excluded Subject Test"), None)
    check("teacher summary setup pending", ex_item is not None
          and ex_item["setupSubjects"] == 1 and ex_item["setupSubjectNames"] == ["Math"]
          and ex_item["marksSubjects"] == 0, json.dumps(d)[:300])
    r = post("/results", {"name": "Remove Subject Test", "examDate": "2026-10-03",
                          "classId": cls_id, "sectionId": sec_id})
    rm_exam = r.json()["data"]
    rm_id = rm_exam["id"]
    names = [s["name"] for s in rm_exam["subjects"]]
    check("shell keeps every subject by default", names == ["Math", "Physics"], json.dumps(names)[:200])
    phys_id = next(s["id"] for s in rm_exam["subjects"] if s["name"] == "Physics")
    r = delete(f"/results/{rm_id}/subjects/{phys_id}")
    names = [s["name"] for s in r.json()["data"]["subjects"]]
    check("exam subject remove", r.status_code == 200 and names == ["Math"], r.content[:300])
    math_id = r.json()["data"]["subjects"][0]["id"]
    r = delete(f"/results/{rm_id}/subjects/{math_id}")
    check("last exam subject kept", r.status_code == 400, r.content[:200])
    r = post("/results", {"name": "All Excluded Test", "examDate": "2026-10-01",
                          "classId": cls_id, "sectionId": sec_id,
                          "excludeSubjects": ["Math", "Physics"]})
    check("all subjects excluded refused", r.status_code == 400, r.content[:200])

    # marks-only mode: admin sets up every subject, each subject's teacher
    # enters only the student marks (config stays admin-owned)
    r = sc.patch("/system/config", data=json.dumps({"examEntryMode": "marks"}),
                 content_type="application/json", **strauth)
    check("marks mode toggle", r.status_code == 200 and r.json()["data"]["examEntryMode"] == "marks",
          r.content[:200])
    r = post("/results", {"name": "Half Yearly", "examDate": "2026-10-06", "classId": cls_id,
                          "sectionId": sec_id,
                          "subjects": [{"name": "Math", "fullMarks": 100, "passMarks": 33,
                                        "cqFull": 70, "cqPass": 23, "mcqFull": 30, "mcqPass": 10,
                                        "passRule": "separate"}]})
    hm = r.json()["data"]
    check("marks mode classic create", r.status_code == 201 and hm["subjects"][0]["configured"] is True,
          r.content[:300])
    hm_id = hm["id"]
    hm_sub_id = hm["subjects"][0]["id"]
    check("marks mode teacher linked", hm["subjects"][0]["teacherName"] == "Karim Sir",
          json.dumps(hm)[:300])
    r = tc.get("/teacher-exams", **tauth)
    check("marks mode teacher list", r.status_code == 200
          and any(e["id"] == hm_id and e["canConfig"] is False for e in r.json()["data"]),
          r.content[:300])
    r = tc.get("/teacher-exams/summary", **tauth)
    d = r.json()["data"]
    hm_item = next((i for i in d["items"] if i["examId"] == hm_id), None)
    check("marks mode summary pending marks", hm_item is not None
          and hm_item["setupSubjects"] == 0 and hm_item["marksSubjects"] == 1,
          json.dumps(d)[:300])
    r = tc.patch(f"/teacher-exams/{hm_id}/subjects/{hm_sub_id}",
                 data=json.dumps({"fullMarks": 120}), content_type="application/json", **tauth)
    check("marks mode teacher config refused", r.status_code == 403, r.content[:200])
    r = tc.post(f"/teacher-exams/{hm_id}/marks",
                data=json.dumps({"subjectId": hm_sub_id,
                                 "marks": [{"studentId": stu_id, "cq": 55, "mcq": 24}]}),
                content_type="application/json", **tauth)
    check("marks mode teacher marks save", r.status_code == 200 and r.json()["data"]["saved"] == 1,
          r.content[:300])
    r = tc.get("/teacher-exams/summary", **tauth)
    d = r.json()["data"]
    check("marks mode summary clears when work done",
          not any(i["examId"] == hm_id for i in d["items"]), json.dumps(d)[:300])
    r = tc.get(f"/teacher-exams/{hm_id}", **tauth)
    check("marks mode teacher detail", r.status_code == 200
          and r.json()["data"]["students"][0]["marks"][hm_sub_id]["total"] == 79,
          r.content[:300])
    r = patch(f"/results/{hm_id}/subjects/{hm_sub_id}", {"fullMarks": 100, "passMarks": 33})
    check("marks mode admin can edit", r.status_code == 200, r.content[:200])
    r = oc.get(f"/teacher-exams/{hm_id}", **oauth)
    check("marks mode ownership enforced", r.status_code == 403, r.content[:200])
    r = sc.patch("/system/config", data=json.dumps({"examEntryMode": "admin"}),
                 content_type="application/json", **strauth)
    check("entry mode back to admin", r.status_code == 200
          and r.json()["data"]["examEntryMode"] == "admin", r.content[:200])
    r = tc.get("/teacher-exams", **tauth)
    check("admin mode teacher list refused", r.status_code == 403, r.content[:200])
    r = tc.get("/teacher-exams/summary", **tauth)
    check("admin mode teacher summary refused", r.status_code == 403, r.content[:200])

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
    r = post("/salary/generate-month", {"month": 10, "year": 2026, "rows": [
        {"teacherId": tch_pid, "basic": 20000, "allowance": 2000, "deduction": 500}]})
    sheets = (r.json().get("data") or {}).get("sheets") or []
    sheet = next((s for s in sheets if s.get("teacherId") == tch_pid), None)
    check("salary generate", r.status_code == 201 and sheet is not None and sheet["net"] == 21500,
          r.content[:300])
    sal_id = (sheet or {}).get("id", "")
    r = post(f"/salary/{sal_id}/pay", {})
    check("salary pay", r.json()["data"]["status"] == "paid", r.content[:200])
    r = post("/leaves", {"teacherId": tch_pid, "type": "casual", "startDate": "2026-10-10",
                         "endDate": "2026-10-11", "note": "family"})
    check("leaves create", r.status_code == 201, r.content[:300])
    lv_id = r.json()["data"]["id"]
    r = patch(f"/leaves/{lv_id}", {"status": "approved"})
    check("leaves approve", r.json()["data"]["status"] == "approved", r.content[:200])

    # sms (templates are super-admin managed; sending is open to admins)
    r = sc.post("/sms/templates",
                data=json.dumps({"name": "Notice", "type": "others", "body": "Hello {{studentName}}"}),
                content_type="application/json", **strauth)
    check("sms template", r.status_code == 201, r.content[:200])
    tpl_id = r.json()["data"]["id"]
    r = post("/sms/bulk", {"templateId": tpl_id, "audience": "guardians", "classId": cls_id})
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
    check("removed /parent/children", r.status_code == 404, r.content[:150])
    r = get("/parent/fees")
    check("removed /parent/fees", r.status_code == 404, r.content[:150])

    runner.teardown_databases(old_config)
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED:", FAIL)
        raise SystemExit(1)


main()
