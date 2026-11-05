"""Phase 10 verification — Dashboard / Reports / Settings / System / Modules / Super dashboard.

Real-server flow check: calls exactly the endpoints the Vue pages call, then reads
back. Writes go through the API only and every change is restored at the end
(try/finally). Test data is named "QA ..." and cleaned up.

Usage:
    python manage.py runserver            # shell 1 (port 8000)
    python tools/phase10_check.py         # shell 2
"""

import json
import time
from datetime import date, timedelta
from urllib import request as urlrequest
from urllib.error import HTTPError
from urllib.parse import urlencode

BASE = "http://127.0.0.1:8000"

PASS = 0
FAIL = 0
NOTES = []


def check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"PASS {label}")
    else:
        FAIL += 1
        print(f"FAIL {label} :: {detail}")


def note(text):
    NOTES.append(text)
    print(f"NOTE {text}")


class _NoRedirect(urlrequest.HTTPRedirectHandler):
    """A 3xx stays a 3xx: removed-route probes should see the jump itself,
    not land on whatever page the redirect leads to."""

    def redirect_request(self, *args, **kwargs):
        return None


NO_REDIRECT_OPENER = urlrequest.build_opener(_NoRedirect())


def api(method, path, token=None, body=None, params=None, follow=True):
    url = BASE + path
    if params:
        cleaned = {k: v for k, v in params.items() if v is not None and v != ""}
        if cleaned:
            url += "?" + urlencode(cleaned)
    payload = json.dumps(body).encode("utf-8") if body is not None else None
    req = urlrequest.Request(url, data=payload, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        opener = urlrequest.urlopen if follow else NO_REDIRECT_OPENER.open
        with opener(req, timeout=30) as resp:
            raw = resp.read()
            try:
                return resp.status, (json.loads(raw) if raw else None)
            except ValueError:
                # Non-JSON body (e.g. Django's HTML error/login pages): the
                # status code is the signal, the body is not ours to parse.
                return resp.status, None
    except HTTPError as exc:
        raw = exc.read()
        try:
            parsed = json.loads(raw) if raw else None
        except Exception:
            parsed = None
        return exc.code, parsed


def login(username, password):
    for attempt in (0, 1):
        status, res = api("POST", "/api/auth/login", body={"username": username, "password": password})
        if status == 429 and attempt == 0:
            print(f"... login throttle for {username}: waiting 61s")
            time.sleep(61)
            continue
        assert status == 200 and isinstance(res, dict) and res.get("access"), (
            f"login {username} failed: {status} {res}"
        )
        return res["access"]
    raise RuntimeError(f"login {username} failed twice")


def data_of(res):
    return (res or {}).get("data")


def cfg_subset(cfg):
    keys = [
        "schoolName", "address", "phone", "schoolStartTime", "schoolEndTime", "lateTime",
        "weeklyHolidays", "holidays", "resultSmsMode", "examEntryMode", "examCombinedSitting",
        "cardCooldownMinutes", "entrySmsEnabled", "exitSmsEnabled",
        "autoCloseEnabled", "autoCloseMinutes",
    ]
    return {k: cfg.get(k) for k in keys}


STATE = {
    "tokens": {},
    "cfg0": {},
    "mods0": [],
    "qa_exam_id": None,
    "qa_cfg_written": False,
    "qa_ledger_ids": [],
    "qa_head_ids": [],
    "qa_heads_created": False,
}


def main():
    admin = login("admin", "admin123")
    superadmin = login("superadmin", "super123")
    teacher = login("teacher", "teacher123")
    parent = login("parent", "parent123")
    STATE["tokens"] = {"admin": admin, "superadmin": superadmin, "teacher": teacher, "parent": parent}
    print("logins ok (admin, superadmin, teacher, parent)")

    st, res = api("GET", "/system/config", superadmin)
    STATE["cfg0"] = cfg_subset(data_of(res) or {})
    st, res = api("GET", "/coaching/modules", superadmin)
    STATE["mods0"] = list(data_of(res).get("enabledModules") or [])
    print("baseline captured: config + module entitlements")

    try:
        phase_10_1(admin)
        phase_10_3(admin)
        phase_10_4(superadmin, admin, teacher, parent)
        phase_10_2(admin, superadmin)
        phase_10_5(superadmin, admin)
        phase_10_6(superadmin, admin)
    finally:
        restore_all()

    print()
    print(f"RESULT: {PASS} passed, {FAIL} failed")
    if NOTES:
        print()
        print("NOTES / findings:")
        for n in NOTES:
            print(f"  - {n}")
    return 1 if FAIL else 0


# --------------------------------------------------------------------------
# 10.1 Dashboard (admin)
# --------------------------------------------------------------------------
def phase_10_1(admin):
    print()
    print("== 10.1 Dashboard ==")
    st, res = api("GET", "/reports/overview", admin)
    ov = data_of(res) or {}
    check("10.1.1 GET /reports/overview 200 + data", st == 200 and bool(ov), f"{st}")
    need = ["totalStudents", "totalTeachers", "presentToday", "duesAmount", "totals",
            "collectedByMonth", "attendanceRate", "passRateByClass", "finance"]
    check("10.1.2 dashboard contract keys", all(k in ov for k in need), f"missing={[k for k in need if k not in ov]}")
    totals = ov.get("totals") or {}
    check("10.1.3 totals block",
          all(k in totals for k in ["students", "activeStudents", "activeTeachers", "collectedThisMonth"]),
          str(totals))

    st, res = api("GET", "/students", admin, params={"perPage": 1})
    students_total = ((data_of(res) or {}).get("pagination") or {}).get("total")
    check("10.1.4 totalStudents == students list total",
          ov.get("totalStudents") == students_total, f"{ov.get('totalStudents')} vs {students_total}")
    check("10.1.5 totals.students == totalStudents", totals.get("students") == ov.get("totalStudents"))

    st, res = api("GET", "/students", admin, params={"perPage": 500})
    _all_students_first = (data_of(res) or {}).get("items") or []
    _active_client = sum(1 for s in _all_students_first if s.get("status") == "active")
    check("10.1.6 activeStudents == client count(status=active)",
          totals.get("activeStudents") == _active_client, f"{totals.get('activeStudents')} vs {_active_client}")

    st, res = api("GET", "/teachers", admin, params={"perPage": 500})
    teachers = (data_of(res) or {}).get("items") or []
    active_teachers = sum(1 for t in teachers if t.get("status") == "active")
    check("10.1.7 activeTeachers == teachers(status=active) count",
          totals.get("activeTeachers") == active_teachers, f"{totals.get('activeTeachers')} vs {active_teachers}")

    months = ov.get("collectedByMonth") or []
    check("10.1.8 collectedByMonth: 6 rows, current month last",
          len(months) == 6 and months[-1].get("month") == date.today().strftime("%Y-%m")
          and months[-1].get("amount") == totals.get("collectedThisMonth"),
          json.dumps(months))
    check("10.1.9 collectedByMonth row shape",
          all({"month", "label", "amount"} <= set(m) for m in months))

    st, res = api("GET", "/payments", admin, params={"perPage": 500})
    pay_items = (data_of(res) or {}).get("items") or []
    pay_total = ((data_of(res) or {}).get("pagination") or {}).get("total", 0)
    fin = ov.get("finance") or {}
    if pay_total is not None and pay_total <= 500:
        paid_sum = round(sum(float(p.get("paid") or 0) for p in pay_items))
        due_sum = round(sum(float(p.get("due") or 0) for p in pay_items))
        due_count = sum(1 for p in pay_items if float(p.get("due") or 0) > 0)
        check("10.1.10 finance.collected == sum(payments.paid)",
              round(float(fin.get("collected") or 0)) == paid_sum, f"{fin.get('collected')} vs {paid_sum}")
        check("10.1.11 finance.due == sum(payments.due)",
              round(float(fin.get("due") or 0)) == due_sum, f"{fin.get('due')} vs {due_sum}")
        check("10.1.12 outstandingCount == payments with due>0",
              fin.get("outstandingCount") == due_count, f"{fin.get('outstandingCount')} vs {due_count}")
    else:
        note(f"payments total {pay_total} > 500 — aggregate cross-checks skipped")

    st, res = api("GET", "/students", admin, params={"perPage": 500})
    all_students = (data_of(res) or {}).get("items") or []
    n_students = ((data_of(res) or {}).get("pagination") or {}).get("total", 0)
    if n_students <= 500:
        stu_due = round(sum(float(s.get("dueAmount") or 0) for s in all_students))
        check("10.1.13 duesAmount == sum(students.dueAmount)",
              round(float(ov.get("duesAmount") or 0)) == stu_due, f"{ov.get('duesAmount')} vs {stu_due}")
    else:
        note(f"students total {n_students} > 500 — dues cross-check skipped")

    today = date.today().isoformat()
    st, res = api("GET", "/attendance", admin, params={"date": today})
    day_rows = data_of(res) or []
    present_today = sum(1 for a in day_rows if a.get("status") in ("present", "late"))
    check("10.1.14 presentToday == today's present+late rows",
          int(ov.get("presentToday") or 0) == present_today, f"{ov.get('presentToday')} vs {present_today}")

    ar = ov.get("attendanceRate") or []
    check("10.1.15 attendanceRate row shape",
          all({"unitId", "percentage", "markedDays", "presentDays"} <= set(r) for r in ar)
          and all(0 <= r["percentage"] <= 100 and r["presentDays"] <= r["markedDays"] for r in ar))
    pr = ov.get("passRateByClass") or []
    check("10.1.16 passRateByClass row shape",
          all({"unitId", "percentage", "exams"} <= set(r) for r in pr))

    # composition reads the dashboard view makes
    st, res = api("GET", "/payments/dues", admin)
    dues = data_of(res)
    check("10.1.17 /payments/dues 200 + list", st == 200 and isinstance(dues, list), f"{st}")
    if isinstance(dues, list) and dues:
        check("10.1.18 dues rows carry dueAmount", all("dueAmount" in r for r in dues))

    st, res = api("GET", "/students", admin, params={"perPage": 5, "ordering": "-created_at"})
    recent = (data_of(res) or {}).get("items") or []
    check("10.1.19 recent students: 5 rows, newest first",
          len(recent) <= 5 and recent == sorted(recent, key=lambda s: s.get("createdAt") or "", reverse=True),
          str([r.get("createdAt") for r in recent]))

    st, res = api("GET", "/attendance/summary", admin)
    summary = data_of(res) or []
    check("10.1.20 attendance summary list", st == 200 and isinstance(summary, list), f"{st}")
    strip_date = summary[0].get("date") if summary and isinstance(summary[0], dict) else today
    st, res = api("GET", "/attendance", admin, params={"date": strip_date})
    check("10.1.21 attendance day sheet for strip date", st == 200, f"{st}")
    st, res = api("GET", "/attendance", admin, params={"limit": 10})
    recent_att = data_of(res) or []
    check("10.1.22 recent attendance limit=10",
          st == 200 and isinstance(recent_att, list) and len(recent_att) <= 10, f"{st}")
    st, res = api("GET", "/results", admin, params={"perPage": 5})
    check("10.1.23 exams list perPage=5", st == 200 and isinstance(data_of(res), dict) and "items" in data_of(res))
    st, res = api("GET", "/meta/classes", admin)
    check("10.1.24 classes list non-empty", st == 200 and isinstance(data_of(res), list) and len(data_of(res)) > 0)
    st, res = api("GET", "/system/config", admin)
    check("10.1.25 config readable (schoolName)", st == 200 and bool((data_of(res) or {}).get("schoolName")))


# --------------------------------------------------------------------------
# 10.3 Settings (admin) — own profile + holidays, platform fields refused
# --------------------------------------------------------------------------
def phase_10_3(admin):
    print()
    print("== 10.3 Settings (admin) ==")
    st, res = api("GET", "/system/config", admin)
    base = data_of(res) or {}
    check("10.3.1 admin GET config 200", st == 200 and bool(base.get("schoolName")))

    wrote = {
        "schoolName": "QA Phase10 School",
        "address": "QA Address 1",
        "phone": "01700000000",
        "schoolStartTime": "08:15",
        "schoolEndTime": "14:45",
        "lateTime": "08:45",
    }
    st, res = api("PATCH", "/system/config", admin, body=wrote)
    back = data_of(res) or {}
    check("10.3.2 admin profile PATCH 200", st == 200, f"{st} {res}")
    check("10.3.3 profile read-back exact", all(back.get(k) == v for k, v in wrote.items()), json.dumps({k: back.get(k) for k in wrote}))

    st, res = api("PATCH", "/system/config", admin, body={"schoolStartTime": "25:99"})
    check("10.3.4 bad time 25:99 -> 400", st == 400, f"{st}")
    st, res = api("PATCH", "/system/config", admin, body={"schoolStartTime": "9:5"})
    check("10.3.5 bad time 9:5 -> 400", st == 400, f"{st}")

    st, res = api("PATCH", "/system/config", admin, body={"lateTime": ""})
    check("10.3.6 blank lateTime clears", st == 200 and (data_of(res) or {}).get("lateTime") == "", f"{st}")

    qa_weekly = ["Fri", "Sat"]
    qa_from = "2098-03-10"
    qa_to = "2098-03-12"
    st, res = api("PATCH", "/system/config", admin, body={
        "weeklyHolidays": qa_weekly,
        "holidays": [{"from": qa_from, "to": qa_to, "label": "QA Break"}],
    })
    back = data_of(res) or {}
    check("10.3.7 weekly+fixed holidays PATCH 200", st == 200, f"{st} {res}")
    check("10.3.8 weeklyHolidays read-back", sorted(back.get("weeklyHolidays") or []) == sorted(qa_weekly))
    spans = back.get("holidays") or []
    check("10.3.9 holiday span read-back",
          len(spans) == 1 and spans[0].get("from") == qa_from and spans[0].get("to") == qa_to and spans[0].get("label") == "QA Break",
          json.dumps(spans))

    st, res = api("PATCH", "/system/config", admin, body={"weeklyHolidays": ["Xyz"]})
    check("10.3.10 bad weekday -> 400", st == 400, f"{st}")
    st, res = api("PATCH", "/system/config", admin, body={"holidays": [{"from": "not-a-date", "to": "", "label": ""}]})
    check("10.3.11 bad holiday from -> 400", st == 400, f"{st}")

    st, res = api("PATCH", "/system/config", admin, body={"holidays": [{"from": "2098-03-20", "to": "2098-03-18", "label": "QA Swap"}]})
    spans = (data_of(res) or {}).get("holidays") or []
    check("10.3.12 to<from swapped on read-back",
          st == 200 and len(spans) == 1 and spans[0].get("from") == "2098-03-18" and spans[0].get("to") == "2098-03-20",
          json.dumps(spans))

    st, res = api("PATCH", "/system/config", admin, body={"examEntryMode": "admin"})
    check("10.3.13 admin platform-field PATCH -> 403", st == 403 and "super admin" in str((res or {}).get("message", "")).lower(), f"{st} {res}")

    st, res = api("GET", "/salary-types", admin)
    check("10.3.14 salary types list (page card)", st == 200 and isinstance(data_of(res), list))


# --------------------------------------------------------------------------
# 10.4 System (super-admin) — platform fields + validations + /school/modules
# --------------------------------------------------------------------------
def phase_10_4(superadmin, admin, teacher, parent):
    print()
    print("== 10.4 System (super-admin) ==")
    st, res = api("GET", "/system/config", superadmin)
    cfg = data_of(res) or {}
    check("10.4.1 superadmin GET config 200", st == 200 and "examEntryMode" in cfg)

    st, res = api("PATCH", "/system/config", superadmin, body={"resultSmsMode": "per_student"})
    check("10.4.2 resultSmsMode per_student read-back", st == 200 and (data_of(res) or {}).get("resultSmsMode") == "per_student", f"{st}")
    st, res = api("PATCH", "/system/config", superadmin, body={"resultSmsMode": "bogus"})
    check("10.4.3 invalid resultSmsMode -> 400 (H16c)", st == 400, f"{st} {res}")

    st, res = api("PATCH", "/system/config", superadmin, body={"examEntryMode": "marks"})
    check("10.4.4 examEntryMode marks read-back", st == 200 and (data_of(res) or {}).get("examEntryMode") == "marks", f"{st}")
    st, res = api("GET", "/school/modules", admin)
    check("10.4.5 /school/modules reflects marks", (data_of(res) or {}).get("examEntryMode") == "marks")
    st, res = api("PATCH", "/system/config", superadmin, body={"examEntryMode": "bogus"})
    check("10.4.6 invalid examEntryMode -> 400", st == 400, f"{st} {res}")

    st, res = api("PATCH", "/system/config", superadmin, body={"examCombinedSitting": True})
    check("10.4.7 combined sitting true read-back", st == 200 and (data_of(res) or {}).get("examCombinedSitting") is True, f"{st}")
    st, res = api("GET", "/school/modules", admin)
    check("10.4.8 /school/modules reflects combined true", (data_of(res) or {}).get("examCombinedSitting") is True)

    st, res = api("PATCH", "/system/config", superadmin, body={"cardCooldownMinutes": 0})
    check("10.4.9 cardCooldown 0 read-back", st == 200 and (data_of(res) or {}).get("cardCooldownMinutes") == 0, f"{st}")
    st, res = api("PATCH", "/system/config", superadmin, body={"cardCooldownMinutes": "abc"})
    check("10.4.10 non-numeric cooldown -> 400 (H16c)", st == 400, f"{st} {res}")
    st, res = api("PATCH", "/system/config", superadmin, body={"cardCooldownMinutes": -1})
    check("10.4.10b negative cooldown -> 400 (H16c)", st == 400, f"{st} {res}")

    st, res = api("PATCH", "/system/config", superadmin, body={"entrySmsEnabled": True, "exitSmsEnabled": True})
    back = data_of(res) or {}
    check("10.4.11 tap SMS toggles read-back", st == 200 and back.get("entrySmsEnabled") is True and back.get("exitSmsEnabled") is True, f"{st}")

    st, res = api("PATCH", "/system/config", superadmin, body={"examEntryMode": "admin"})
    check("10.4.12 switch examEntryMode admin (classic create next)", st == 200 and (data_of(res) or {}).get("examEntryMode") == "admin", f"{st}")

    st, res = api("GET", "/system/config", teacher)
    check("10.4.13 teacher read config 200 (read open)", st == 200)
    st, res = api("PATCH", "/system/config", teacher, body={"schoolName": "QA Teacher Hack"})
    check("10.4.14 teacher PATCH config -> 403", st == 403, f"{st}")
    st, res = api("PUT", "/coaching/modules", admin, body={"enabledModules": []})
    check("10.4.15 admin PUT /coaching/modules -> 403", st == 403, f"{st}")
    st, res = api("PUT", "/coaching/modules", teacher, body={"enabledModules": []})
    check("10.4.16 teacher PUT /coaching/modules -> 403", st == 403, f"{st}")
    st, res = api("PUT", "/coaching/modules", parent, body={"enabledModules": []})
    check("10.4.17 parent PUT /coaching/modules -> 403", st == 403, f"{st}")


# --------------------------------------------------------------------------
# 10.2 Reports (admin) — datasets, pass-rate via QA exam, ledger presets
# --------------------------------------------------------------------------
def phase_10_2(admin, superadmin):
    print()
    print("== 10.2 Reports ==")
    st, res = api("GET", "/students", admin, params={"perPage": 500})
    d = data_of(res) or {}
    check("10.2.1 students perPage=500 (chart dataset)",
          st == 200 and len(d.get("items") or []) == min(d.get("pagination", {}).get("total", 0), 500))
    st, res = api("GET", "/teachers", admin, params={"perPage": 500})
    check("10.2.2 teachers perPage=500", st == 200)
    st, res = api("GET", "/meta/classes", admin)
    classes = data_of(res) or []
    check("10.2.3 classes list for charts", st == 200 and len(classes) > 0)

    # --- QA exam cycle: create -> marks -> publish -> read-back -> delete
    st, res = api("GET", "/results", admin, params={"perPage": 1})
    exams_baseline = ((data_of(res) or {}).get("pagination") or {}).get("total", 0)

    st, res = api("GET", "/reports/overview", admin)
    ov_before = data_of(res) or {}
    pr_before = {r["unitId"]: r for r in (ov_before.get("passRateByClass") or [])}

    st, res = api("GET", "/students", admin, params={"perPage": 500})
    all_students = (data_of(res) or {}).get("items") or []
    by_class = {}
    for s in all_students:
        by_class.setdefault(s.get("classId"), []).append(s)

    chosen = None
    for c in classes:
        group = sorted(by_class.get(c.get("id"), []), key=lambda r: str(r.get("roll") or ""))
        if len(group) < 2:
            continue
        st, res = api("GET", "/meta/subjects", admin, params={"unitId": c.get("id")})
        subjects = data_of(res) or []
        if not subjects:
            continue
        chosen = (c, group[:2], subjects[0])
        break
    check("10.2.4 class with 2 students + 1 subject found", chosen is not None)
    if not chosen:
        note("no class with >=2 students and a subject — exam cycle skipped")
        ledger_checks(admin)
        return

    c, group, subject = chosen
    payload = {
        "name": "QA Phase10 Exam",
        "examDate": "2098-06-15",
        "classId": c["id"],
        "sectionId": "",
        "departmentId": "",
        "subjects": [{
            "name": subject["label"], "fullMarks": 100, "passMarks": 33,
            "cqFull": 100, "cqPass": 33, "mcqFull": 0, "mcqPass": 0, "passRule": "separate",
        }],
    }
    st, res = api("POST", "/results", admin, body=payload)
    exam = data_of(res) or {}
    check("10.2.5 QA exam create 201", st == 201 and exam.get("name") == "QA Phase10 Exam", f"{st} {res}")
    if st != 201:
        ledger_checks(admin)
        return
    STATE["qa_exam_id"] = exam["id"]
    exam_sub_id = exam["subjects"][0]["id"]

    entries = {"entries": [
        {"studentId": group[0]["id"], "marks": [{"subjectId": exam_sub_id, "cq": 80}]},
        {"studentId": group[1]["id"], "marks": [{"subjectId": exam_sub_id, "cq": 20}]},
    ]}
    st, res = api("POST", f"/results/{STATE['qa_exam_id']}/entries", admin, body=entries)
    check("10.2.6 marks save (saved=2)", st == 200 and (data_of(res) or {}).get("saved") == 2, f"{st} {res}")

    st, res = api("PATCH", f"/results/{STATE['qa_exam_id']}", admin, body={"status": "published"})
    check("10.2.7 publish 200", st == 200 and (data_of(res) or {}).get("status") == "published", f"{st} {res}")

    st, res = api("GET", f"/results/{STATE['qa_exam_id']}/results", admin)
    report = data_of(res) or {}
    summary = report.get("summary") or {}
    rows = report.get("rows") or []
    check("10.2.8 report summary 2/1/1 passRate 50",
          summary.get("students") == 2 and summary.get("passed") == 1 and summary.get("failed") == 1 and summary.get("passRate") == 50,
          json.dumps(summary))
    check("10.2.9 report rows ordered pass-first + totals",
          len(rows) == 2 and rows[0].get("studentId") == group[0]["id"] and rows[0].get("passed") is True
          and rows[1].get("studentId") == group[1]["id"] and rows[1].get("passed") is False
          and rows[0].get("total") == 80 and rows[1].get("total") == 20,
          json.dumps([{k: r.get(k) for k in ("studentId", "total", "passed")} for r in rows]))

    st, res = api("GET", "/reports/overview", admin)
    pr_after = {r["unitId"]: r for r in ((data_of(res) or {}).get("passRateByClass") or [])}
    row = pr_after.get(c["id"]) or {}
    before_row = pr_before.get(c["id"]) or {}
    base_exams = int(before_row.get("exams") or 0)
    check("10.2.10 reports passRateByClass picks up published exam",
          int(row.get("exams") or 0) == base_exams + 1 and (base_exams > 0 or row.get("percentage") == 50),
          f"before={before_row} after={row}")

    st, res = api("GET", "/results", admin, params={"perPage": 500})
    items = (data_of(res) or {}).get("items") or []
    latest = next((e for e in items if e.get("status") == "published"), None)
    check("10.2.11 ReportsView 'latest published' resolves to QA exam",
          latest is not None and latest.get("id") == STATE["qa_exam_id"], json.dumps(latest))

    st, res = api("DELETE", f"/results/{STATE['qa_exam_id']}", admin)
    check("10.2.12 QA exam delete 200", st == 200, f"{st}")
    st, res = api("GET", f"/results/{STATE['qa_exam_id']}", admin)
    check("10.2.13 QA exam gone (404)", st == 404, f"{st}")
    st, res = api("GET", "/results", admin, params={"perPage": 1})
    total_after = ((data_of(res) or {}).get("pagination") or {}).get("total", 0)
    check("10.2.14 exams total back to baseline", total_after == exams_baseline, f"{total_after} vs {exams_baseline}")
    STATE["qa_exam_id"] = None

    ledger_checks(admin)


def ledger_checks(admin):
    # --- QA ledger rows: create -> summary math -> delete -> restore
    st, res = api("POST", "/ledger", admin, body={"kind": "income", "head": "QA Phase10 Income", "amount": 1000, "date": "2098-01-05", "note": "QA"})
    inc = data_of(res) or {}
    check("10.2.15 QA ledger income create", st in (200, 201) and inc.get("amount") == 1000, f"{st} {res}")
    st, res = api("POST", "/ledger", admin, body={"kind": "expense", "head": "QA Phase10 Expense", "amount": 250, "date": "2098-01-06", "note": "QA"})
    exp = data_of(res) or {}
    check("10.2.16 QA ledger expense create", st in (200, 201) and exp.get("amount") == 250, f"{st} {res}")
    if inc.get("id"):
        STATE["qa_ledger_ids"].append(inc["id"])
    if exp.get("id"):
        STATE["qa_ledger_ids"].append(exp["id"])
    STATE["qa_heads_created"] = True

    st, res = api("GET", "/ledger/summary", admin, params={"from": "2098-01-01", "to": "2098-01-31"})
    s1 = data_of(res) or {}
    check("10.2.17 period totals 1000/250/2",
          s1.get("totalIn") == 1000 and s1.get("totalOut") == 250 and s1.get("count") == 2, json.dumps(s1))
    check("10.2.18 closing = opening + in - out",
          round(s1.get("closingBalance", 0), 2) == round(s1.get("openingBalance", 0) + s1.get("totalIn", 0) - s1.get("totalOut", 0), 2),
          f"closing={s1.get('closingBalance')} opening={s1.get('openingBalance')}")

    st, res = api("GET", "/ledger/summary", admin, params={"to": "2097-12-31"})
    s0 = data_of(res) or {}
    check("10.2.19 opening == prior-period closing (carry-forward)",
          round(s1.get("openingBalance", 0), 2) == round(s0.get("closingBalance", 0), 2),
          f"opening={s1.get('openingBalance')} prior closing={s0.get('closingBalance')}")

    heads = s1.get("byHead") or []
    qa_heads = [h for h in heads if str(h.get("head", "")).startswith("QA Phase10")]
    check("10.2.20 byHead carries QA heads with counts",
          len(qa_heads) == 2 and all(h.get("count") == 1 for h in qa_heads), json.dumps(qa_heads))
    by_month = s1.get("byMonth") or []
    jan = next((m for m in by_month if m.get("month") == "2098-01"), None)
    check("10.2.21 byMonth 2098-01 income/expense",
          jan is not None and jan.get("income") == 1000 and jan.get("expense") == 250, json.dumps(by_month))

    st, res = api("GET", "/ledger/summary", admin)
    check("10.2.22 full preset openingBalance 0", (data_of(res) or {}).get("openingBalance") == 0)

    st, res = api("GET", "/ledger-heads", admin)
    heads_all = data_of(res) or []
    STATE["qa_head_ids"] = [h["id"] for h in heads_all if str(h.get("name", "")).startswith("QA Phase10")]

    for tid in list(STATE["qa_ledger_ids"]):
        st, res = api("DELETE", f"/ledger/{tid}", admin)
        check(f"10.2.23 QA ledger row delete {tid}", st == 200, f"{st} {res}")
    STATE["qa_ledger_ids"] = []
    st, res = api("GET", "/ledger/summary", admin, params={"from": "2098-01-01", "to": "2098-01-31"})
    s2 = data_of(res) or {}
    check("10.2.24 window clean after delete", s2.get("totalIn") == 0 and s2.get("totalOut") == 0 and s2.get("count") == 0, json.dumps(s2))


# --------------------------------------------------------------------------
# 10.5 Modules (super-admin) — entitlements + API gate E2E
# --------------------------------------------------------------------------
def phase_10_5(superadmin, admin):
    print()
    print("== 10.5 Modules ==")
    baseline = STATE["mods0"]
    st, res = api("GET", "/coaching/modules", admin)
    mods = data_of(res) or {}
    check("10.5.1 GET /coaching/modules (read open) 200",
          st == 200 and set(mods.get("enabledModules") or []) == set(baseline) and mods.get("suspended") is False,
          json.dumps(mods))

    without_notice = [k for k in baseline if k != "notice"]
    st, res = api("PUT", "/coaching/modules", superadmin, body={"enabledModules": without_notice})
    check("10.5.2 PUT remove notice 200", st == 200 and "notice" not in set((data_of(res) or {}).get("enabledModules") or []), f"{st}")

    st, res = api("GET", "/school/modules", admin)
    check("10.5.3 /school/modules hides notice", "notice" not in set((data_of(res) or {}).get("modules") or []))
    st, res = api("GET", "/events", admin)
    check("10.5.4 admin /events -> 403 while notice off", st == 403, f"{st}")
    st, res = api("GET", "/events", superadmin)
    check("10.5.5 superadmin /events 200 (module bypass)", st == 200, f"{st}")

    st, res = api("PUT", "/coaching/modules", superadmin, body={"enabledModules": baseline})
    check("10.5.6 restore entitlements 200", st == 200)
    st, res = api("GET", "/school/modules", admin)
    check("10.5.7 /school/modules has notice again", "notice" in set((data_of(res) or {}).get("modules") or []))
    st, res = api("GET", "/events", admin)
    check("10.5.8 admin /events 200 after restore", st == 200, f"{st}")

    st, res = api("PUT", "/coaching/modules", superadmin, body={"enabledModules": baseline + ["qa_bogus"]})
    check("10.5.9 bogus module key filtered",
          set((data_of(res) or {}).get("enabledModules") or []) == set(baseline), json.dumps(data_of(res)))

    if "payroll" in baseline and "students" in baseline:
        no_students = [k for k in baseline if k != "students"]
        st, res = api("PUT", "/coaching/modules", superadmin, body={"enabledModules": no_students})
        check("10.5.10 payroll dependency re-adds students",
              "students" in set((data_of(res) or {}).get("enabledModules") or []), json.dumps(data_of(res)))
        st, res = api("PUT", "/coaching/modules", superadmin, body={"enabledModules": baseline})
    else:
        note("payroll/students not both in baseline — dependency sub-check skipped")

    st, res = api("PUT", "/coaching/modules", superadmin, body={"enabledModules": []})
    d = data_of(res) or {}
    check("10.5.11 empty list accepted + suspended flag",
          st == 200 and d.get("enabledModules") == [] and d.get("suspended") is True, json.dumps(d))
    st, res = api("GET", "/school/modules", admin)
    check("10.5.11b /school/modules empty while suspended (H16a aligned)",
          (data_of(res) or {}).get("modules") == [], json.dumps(data_of(res)))
    st, res = api("GET", "/students", admin)
    check("10.5.12 admin /students -> 403 while students module off", st == 403, f"{st}")
    st, res = api("GET", "/students", superadmin)
    check("10.5.13 superadmin /students 200 (module bypass)", st == 200, f"{st}")

    st, res = api("PUT", "/coaching/modules", superadmin, body={"enabledModules": baseline})
    check("10.5.14 entitlements restored to baseline",
          set((data_of(res) or {}).get("enabledModules") or []) == set(baseline))
    st, res = api("GET", "/students", admin)
    check("10.5.15 admin /students 200 after restore", st == 200, f"{st}")


# --------------------------------------------------------------------------
# 10.6 Super dashboard (super-admin) — composed numbers + endpoint probes
# --------------------------------------------------------------------------
def phase_10_6(superadmin, admin):
    print()
    print("== 10.6 Super dashboard ==")
    st, res = api("GET", "/students", superadmin, params={"perPage": 500})
    d = data_of(res) or {}
    students_total = d.get("pagination", {}).get("total", 0)
    check("10.6.1 students 500 for card count",
          st == 200 and len(d.get("items") or []) == min(students_total, 500), f"{st}")
    st, res = api("GET", "/teachers", superadmin, params={"perPage": 500})
    teachers_total = (data_of(res) or {}).get("pagination", {}).get("total", 0)
    check("10.6.2 teachers 500 for card count", st == 200)
    st, res = api("GET", "/payments", superadmin, params={"perPage": 500})
    payd = data_of(res) or {}
    pay_total = (payd.get("pagination") or {}).get("total", 0)
    collected = round(sum(float(p.get("paid") or 0) for p in (payd.get("items") or [])))
    st, res = api("GET", "/reports/overview", admin)
    ov = data_of(res) or {}
    fin = ov.get("finance") or {}
    if pay_total <= 500:
        check("10.6.3 collected sum == reports finance.collected",
              collected == round(float(fin.get("collected") or 0)), f"{collected} vs {fin.get('collected')}")
    else:
        note(f"payments total {pay_total} > 500 — 10.6 collected cross-check skipped")
    st, res = api("GET", "/students", superadmin, params={"perPage": 500})
    stu_items = (data_of(res) or {}).get("items") or []
    if students_total <= 500:
        stu_dues = round(sum(float(s.get("dueAmount") or 0) for s in stu_items))
        check("10.6.4 students dueAmount sum == reports duesAmount",
              stu_dues == round(float(ov.get("duesAmount") or 0)), f"{stu_dues} vs {ov.get('duesAmount')}")
    else:
        note(f"students total {students_total} > 500 — 10.6 dues cross-check skipped")
    st, res = api("GET", "/system/config", superadmin)
    enabled = (data_of(res) or {}).get("enabledModules") or []
    check("10.6.5 settings enabledModules count == baseline",
          set(enabled) == set(STATE["mods0"]), json.dumps(enabled))

    # H16b applied: UI-unused platform endpoints removed — the routes must 404.
    st, res = api("GET", "/super-admin/dashboard", superadmin)
    check("10.6.6 /super-admin/dashboard removed (404, superadmin)", st == 404, f"{st}")
    st, res = api("GET", "/super-admin/dashboard", admin)
    check("10.6.7 /super-admin/dashboard removed (404, admin)", st == 404, f"{st}")

    st, res = api("GET", "/modules", admin)
    check("10.6.8 /modules removed (404)", st == 404, f"{st}")
    st, res = api("PUT", "/modules/core", superadmin, body={"basePrice": 1})
    check("10.6.9 /modules/<key> removed (404, superadmin)", st == 404, f"{st}")

    st, res = api("GET", "/admin/credentials", superadmin, follow=False)
    check("10.6.10 /admin/credentials removed (302 admin slash-redirect, not followed)",
          st in (302, 404), f"{st}")
    st, res = api("POST", "/admin/credentials", superadmin, body={"email": "qa@example.com", "password": "secret123"}, follow=False)
    check("10.6.11 /admin/credentials POST removed (no API: 302/403/404)",
          st in (302, 403, 404), f"{st}")
    st, res = api("POST", "/coach-admins/password", superadmin, body={"currentPassword": "x", "newPassword": "y"})
    check("10.6.12 /coach-admins/password alias removed (404)", st == 404, f"{st}")
    note("H16b applied: removed routes 404; /admin/credentials path now falls into Django admin's "
         "catch-all (302 slash-redirect, 403 CSRF on raw POST) — no longer an API surface; "
         "/auth/change-password + /coaching/modules remain (covered above)")


# --------------------------------------------------------------------------
# Restore + cleanup
# --------------------------------------------------------------------------
def restore_all():
    print()
    print("== restore & cleanup ==")
    superadmin = STATE["tokens"].get("superadmin")
    admin = STATE["tokens"].get("admin")
    cfg0 = STATE["cfg0"]

    if STATE["qa_exam_id"]:
        st, res = api("DELETE", f"/results/{STATE['qa_exam_id']}", admin)
        print(f"  cleanup QA exam {STATE['qa_exam_id']}: {st}")
        STATE["qa_exam_id"] = None

    for tid in list(STATE["qa_ledger_ids"]):
        st, res = api("DELETE", f"/ledger/{tid}", admin)
        print(f"  cleanup QA ledger {tid}: {st}")
    STATE["qa_ledger_ids"] = []

    if STATE["qa_heads_created"]:
        st, res = api("GET", "/ledger-heads", admin)
        for h in data_of(res) or []:
            if str(h.get("name", "")).startswith("QA Phase10"):
                st, res = api("DELETE", f"/ledger-heads/{h['id']}", admin)
                print(f"  cleanup QA head {h['name']}: {st}")
        st, res = api("GET", "/ledger-heads", admin)
        left = [h["name"] for h in (data_of(res) or []) if str(h.get("name", "")).startswith("QA Phase10")]
        check("restore: QA ledger heads removed", not left, str(left))

    body = {
        "schoolName": cfg0.get("schoolName") or "",
        "address": cfg0.get("address") or "",
        "phone": cfg0.get("phone") or "",
        "schoolStartTime": cfg0.get("schoolStartTime") or "",
        "schoolEndTime": cfg0.get("schoolEndTime") or "",
        "lateTime": cfg0.get("lateTime") or "",
        "weeklyHolidays": cfg0.get("weeklyHolidays") or [],
        "holidays": cfg0.get("holidays") or [],
        "resultSmsMode": cfg0.get("resultSmsMode") or "after_publish",
        "examEntryMode": cfg0.get("examEntryMode") or "admin",
        "examCombinedSitting": bool(cfg0.get("examCombinedSitting")),
        "cardCooldownMinutes": cfg0.get("cardCooldownMinutes") if cfg0.get("cardCooldownMinutes") is not None else 1,
        "entrySmsEnabled": bool(cfg0.get("entrySmsEnabled")),
        "exitSmsEnabled": bool(cfg0.get("exitSmsEnabled")),
        "autoCloseEnabled": bool(cfg0.get("autoCloseEnabled")),
        "autoCloseMinutes": cfg0.get("autoCloseMinutes") if cfg0.get("autoCloseMinutes") is not None else 60,
    }
    st, res = api("PATCH", "/system/config", superadmin, body=body)
    back = cfg_subset(data_of(res) or {})
    same = (
        back.get("schoolName") == cfg0.get("schoolName")
        and back.get("address") == cfg0.get("address")
        and back.get("phone") == cfg0.get("phone")
        and back.get("schoolStartTime") == cfg0.get("schoolStartTime")
        and back.get("schoolEndTime") == cfg0.get("schoolEndTime")
        and (back.get("lateTime") or "") == (cfg0.get("lateTime") or "")
        and sorted(back.get("weeklyHolidays") or []) == sorted(cfg0.get("weeklyHolidays") or [])
        and json.dumps(back.get("holidays") or [], sort_keys=True) == json.dumps(cfg0.get("holidays") or [], sort_keys=True)
        and back.get("resultSmsMode") == cfg0.get("resultSmsMode")
        and back.get("examEntryMode") == cfg0.get("examEntryMode")
        and bool(back.get("examCombinedSitting")) == bool(cfg0.get("examCombinedSitting"))
        and back.get("cardCooldownMinutes") == cfg0.get("cardCooldownMinutes")
        and bool(back.get("entrySmsEnabled")) == bool(cfg0.get("entrySmsEnabled"))
        and bool(back.get("exitSmsEnabled")) == bool(cfg0.get("exitSmsEnabled"))
        and bool(back.get("autoCloseEnabled")) == bool(cfg0.get("autoCloseEnabled"))
        and back.get("autoCloseMinutes") == cfg0.get("autoCloseMinutes")
    )
    check("restore: config back to baseline", st == 200 and same, json.dumps(back))

    st, res = api("PUT", "/coaching/modules", superadmin, body={"enabledModules": STATE["mods0"]})
    check("restore: module entitlements back to baseline",
          set((data_of(res) or {}).get("enabledModules") or []) == set(STATE["mods0"]))
    st, res = api("GET", "/school/modules", admin)
    check("restore: /school/modules back to baseline",
          set((data_of(res) or {}).get("modules") or []) == set(STATE["mods0"]))


if __name__ == "__main__":
    raise SystemExit(main())
