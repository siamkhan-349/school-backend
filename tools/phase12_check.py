"""Phase 12 verification (ROADMAP) — permission matrix, session scoping,
message passthrough, print/export data.

Covers the phase-12 rows that can be pinned at the API, plus the 0.2 guard
inputs:

- 0.2 support: signed-out 401s, /school/modules bootstrap shape. The guard
  chain itself (auth -> modules fetch -> suspended -> permission -> module
  gate -> role landing) and the new /suspended lockout are code-read items.
- 12.1 permission matrix: admin/teacher/parent (plus superadmin/accountant/
  monitor) x page endpoints. Includes the phase-12 tightening: /reports/
  overview, the ledger family and /staff-attendance are now management-only.
- 12.3 session scoping: /meta/sessions CRUD; classes/students stay identical
  across a session create/update/delete; sessionId compat keys read "".
- 12.5 error messages: backend envelope messages exist for the 400s the UI
  surfaces (duplicate session, wrong password).
- 12.6 print feeds: receipt (RCP number + breakdown), result sheet rows with
  rank (merit list / report card / result card source), routine list.
- 12.8 export feeds: the full-list endpoints the CSV/PDF buttons fetch.

QA rows are named "QA Phase12 ..." and cleaned in finally. The monitor login
cannot be created through /coaching/users (role not in ALLOWED_ROLES), so it
is ORM-created for the probe and ORM-removed afterwards.

Usage:
    python manage.py runserver            # shell 1 (port 8000)
    python tools/phase12_check.py         # shell 2, from school_backend/
"""

import json
import os
import sys
import time
from datetime import date
from urllib import request as urlrequest
from urllib.error import HTTPError
from urllib.parse import urlencode

BASE = "http://127.0.0.1:8000"

PASS = 0
FAIL = 0
NOTES = []

QA_SESSION_LABEL = "QA Phase12 2027"
QA_ACC_USERNAME = "qa_phase12_acc"
QA_MONITOR_USERNAME = "qa_phase12_monitor"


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


def api(method, path, token=None, body=None, params=None):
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
        with urlrequest.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            try:
                return resp.status, (json.loads(raw) if raw else None)
            except ValueError:
                return resp.status, None
    except HTTPError as exc:
        raw = exc.read()
        try:
            parsed = json.loads(raw) if raw else None
        except Exception:
            parsed = None
        return exc.code, parsed


def login_raw(username, password):
    status, res = 0, None
    for attempt in (0, 1):
        status, res = api(
            "POST", "/api/auth/login",
            body={"username": username, "password": password},
        )
        if status == 429 and attempt == 0:
            print(f"... login throttle for {username}: waiting 61s")
            time.sleep(61)
            continue
        return status, res
    return status, res


def login(username, password):
    status, res = login_raw(username, password)
    assert status == 200 and isinstance(res, dict) and res.get("access"), (
        f"login {username} failed: {status} {res}"
    )
    return res["access"]


def data_of(res):
    return (res or {}).get("data")


def items_of(res):
    d = data_of(res)
    if isinstance(d, dict):
        return d.get("items") or []
    if isinstance(d, list):
        return d
    return []


def total_of(res):
    d = data_of(res)
    if isinstance(d, dict):
        return (d.get("pagination") or {}).get("total", 0)
    return len(d or [])


def _django_setup():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if root not in sys.path:
        sys.path.insert(0, root)
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django

    django.setup()


def orm_create_monitor():
    """Role 'monitor' is not creatable through /coaching/users, so the QA
    monitor probe account is made directly against the same database."""
    _django_setup()
    from accounts.models import User

    User.objects.filter(username=QA_MONITOR_USERNAME).delete()
    user = User.objects.create(
        username=QA_MONITOR_USERNAME,
        name="QA Phase12 Monitor",
        role=User.Role.MONITOR,
        status=User.Status.ACTIVE,
    )
    user.set_password("qa12monpass")
    user.save()
    return user.pk


def orm_delete_monitor():
    try:
        _django_setup()
        from accounts.models import User

        removed, _ = User.objects.filter(username=QA_MONITOR_USERNAME).delete()
        print(f"  ORM cleanup: monitor QA user removed ({removed} row(s))")
    except Exception as exc:
        note(f"ORM monitor cleanup failed: {exc!r} - remove {QA_MONITOR_USERNAME} by hand")


STATE = {"tokens": {}, "baseline": {}}


def matrix_check(label, path, expected, params=None, method="GET", body=None):
    """Probe one endpoint with every role that has a token and pin the codes."""
    for role, want in expected.items():
        token = STATE["tokens"].get(role)
        if not token:
            note(f"12.1 {label} [{role}]: no token - skipped")
            continue
        st, res = api(method, path, token, body=body, params=params)
        ok = st in want if isinstance(want, (list, tuple, set)) else st == want
        check(f"12.1 {label} [{role}] -> {want}", ok, f"{st} {str(res)[:200]}")


def classes_of(admin):
    st, res = api("GET", "/meta/classes", admin)
    assert st == 200 and isinstance(data_of(res), list), f"/meta/classes {st} {res}"
    return data_of(res)


def classes_snapshot(admin):
    return [(r.get("id"), r.get("label"), r.get("sortOrder")) for r in classes_of(admin)]


def sessions_of(admin):
    st, res = api("GET", "/meta/sessions", admin)
    assert st == 200 and isinstance(data_of(res), list), f"/meta/sessions {st} {res}"
    return data_of(res)


def session_labels(admin):
    return sorted(str(s.get("label")) for s in sessions_of(admin))


# --------------------------------------------------------------------------
# 0.2 — guard support probes
# --------------------------------------------------------------------------
def phase_0_2(admin):
    print()
    print("== 0.2 router guard (API support) ==")
    st, _ = api("GET", "/school/modules")
    check("0.2.1 signed-out /school/modules -> 401", st == 401, f"{st}")
    st, _ = api("GET", "/students")
    check("0.2.2 signed-out /students -> 401", st == 401, f"{st}")
    st, _ = api("GET", "/api/auth/me")
    check("0.2.3 signed-out /api/auth/me -> 401", st == 401, f"{st}")
    st, res = api("GET", "/api/auth/me", admin)
    check("0.2.4 signed-in /api/auth/me carries the role",
          st == 200 and res.get("role") == "admin", f"{st} {res}")
    st, res = api("GET", "/school/modules", admin)
    d = data_of(res) or {}
    check("0.2.5 /school/modules bootstrap shape (modules/examEntryMode/combined)",
          st == 200 and isinstance(d.get("modules"), list) and d.get("modules")
          and d.get("examEntryMode") in ("admin", "teacher", "marks")
          and isinstance(d.get("examCombinedSitting"), bool),
          f"{st} {d}")
    STATE["modules"] = set(d.get("modules") or [])
    needed = {"students", "payment", "exam_result", "routine", "attendance", "payroll", "notice"}
    check("0.2.6 matrix precondition: probe modules enabled",
          needed.issubset(STATE["modules"]),
          f"missing={sorted(needed - STATE['modules'])}")
    note("0.2 code-read: guard order (auth -> modules fetch -> /suspended lockout -> "
         "permission -> module gate -> role landing), superadmin exempt from the "
         "suspended lockout, session-expired listener in main.ts")


# --------------------------------------------------------------------------
# 12.1 — permission matrix
# --------------------------------------------------------------------------
def phase_12_1(admin, teacher, parent, child, foreign):
    print()
    print("== 12.1 permission matrix ==")
    T = STATE["tokens"]

    st, res = api("GET", "/system/config", admin)
    mode = (data_of(res) or {}).get("examEntryMode", "admin")
    if mode == "admin":
        matrix_check("teacher-exams (mode=admin: nobody)", "/teacher-exams",
                     {"teacher": 403, "admin": 403, "superadmin": 403, "accountant": 403,
                      "parent": 403, "monitor": 403})
    else:
        expected = {"teacher": 200, "admin": 404, "superadmin": 404, "accountant": 404,
                    "parent": 404, "monitor": 404}
        matrix_check("teacher-exams (own panel only)", "/teacher-exams", expected)

    matrix_check("/results (admin exam list only)", "/results",
                 {"admin": 200, "superadmin": 200, "accountant": 403, "teacher": 403,
                  "parent": 403, "monitor": 403},
                 params={"perPage": 1})

    matrix_check("/coaching/users (admin-only reads)", "/coaching/users",
                 {"admin": 200, "superadmin": 200, "accountant": 403, "teacher": 403,
                  "parent": 403, "monitor": 403})

    matrix_check("/coaching/modules read (entitlement)", "/coaching/modules",
                 {r: 200 for r in T})

    st, res = api("GET", "/coaching/modules", admin)
    current = set((data_of(res) or {}).get("enabledModules") or [])
    matrix_check("/coaching/modules write (superadmin only)", "/coaching/modules",
                 {"admin": 403, "accountant": 403, "teacher": 403, "parent": 403,
                  "monitor": 403},
                 method="PUT", body={"enabledModules": sorted(current)})
    st, res = api("PUT", "/coaching/modules", T["superadmin"],
                  body={"enabledModules": sorted(current)})
    check("12.1 /coaching/modules superadmin write (same list) -> 200",
          st == 200 and set((data_of(res) or {}).get("enabledModules") or []) == current,
          f"{st} {res}")
    st, res = api("GET", "/coaching/modules", admin)
    check("12.1 module list read-back unchanged",
          set((data_of(res) or {}).get("enabledModules") or []) == current,
          f"{res}")

    matrix_check("/parent/results own child", "/parent/results",
                 {"parent": 200, "admin": 200, "superadmin": 200, "accountant": 200,
                  "teacher": 403, "monitor": 403},
                 params={"studentId": child["id"]})
    st, res = api("GET", "/parent/results", T["parent"], params={"studentId": foreign["id"]})
    check("12.1 /parent/results foreign child [parent] -> 403", st == 403, f"{st} {res}")

    matrix_check("/leaves (teacher own, parent none)", "/leaves",
                 {"admin": 200, "superadmin": 200, "accountant": 200, "teacher": 200,
                  "monitor": 200, "parent": 403},
                 params={"perPage": 1})

    matrix_check("/salary (teacher own, parent none)", "/salary",
                 {"admin": 200, "superadmin": 200, "accountant": 200, "teacher": 200,
                  "monitor": 403, "parent": 403},
                 params={"perPage": 1})

    matrix_check("/students read (parent scoped)", "/students",
                 {"admin": 200, "superadmin": 200, "accountant": 200, "teacher": 200,
                  "monitor": 200, "parent": 200},
                 params={"perPage": 500})
    st, res = api("GET", "/students", T["parent"], params={"perPage": 500})
    pitems = items_of(res)
    check("12.1 parent /students list is exactly the linked child scope",
          st == 200 and pitems and {s.get("id") for s in pitems} == {child["id"]},
          f"{st} ids={[s.get('id') for s in pitems][:6]}")
    st, res = api("GET", f"/students/{foreign['id']}", T["parent"])
    check("12.1 parent /students/<foreign> -> 404", st == 404, f"{st} {res}")

    matrix_check("/payments read", "/payments",
                 {r: 200 for r in T}, params={"perPage": 5})
    st, res = api("GET", "/payments", T["parent"], params={"perPage": 500})
    ppays = items_of(res)
    check("12.1 parent /payments only own child's rows",
          st == 200 and all(str(p.get("studentId")) == child["id"] for p in ppays),
          f"{st} rows={len(ppays)}")

    matrix_check("/reports/overview (tightened: management only)", "/reports/overview",
                 {"admin": 200, "superadmin": 200, "accountant": 200, "teacher": 403,
                  "parent": 403, "monitor": 403})

    matrix_check("/ledger (tightened: management only)", "/ledger",
                 {"admin": 200, "superadmin": 200, "accountant": 200, "teacher": 403,
                  "parent": 403, "monitor": 403},
                 params={"perPage": 1})
    matrix_check("/ledger/summary (tightened)", "/ledger/summary",
                 {"admin": 200, "superadmin": 200, "accountant": 200, "teacher": 403,
                  "parent": 403, "monitor": 403})
    matrix_check("/ledger-heads (tightened: management only)", "/ledger-heads",
                 {"admin": 200, "superadmin": 200, "accountant": 200, "teacher": 403,
                  "parent": 403, "monitor": 403})

    matrix_check("/staff-attendance (tightened: management only)", "/staff-attendance",
                 {"admin": 200, "superadmin": 200, "accountant": 200, "teacher": 403,
                  "parent": 403, "monitor": 403})

    matrix_check("/meta/sessions read (labels open)", "/meta/sessions",
                 {r: 200 for r in T})
    matrix_check("/meta/sessions write blocked", "/meta/sessions",
                 {"teacher": 403, "parent": 403},
                 method="POST", body={"label": "QA Phase12 Perm"})

    matrix_check("/system/config read", "/system/config", {r: 200 for r in T})
    matrix_check("/system/config write blocked", "/system/config",
                 {"teacher": 403}, method="PUT", body={})

    matrix_check("/school/modules (all signed-in)", "/school/modules", {r: 200 for r in T})
    matrix_check("/routines read", "/routines", {r: 200 for r in T})

    note("12.1 note: /attendance and /events reads stay open to any signed-in role "
         "(accepted H6 design - frontend page gate + write gates checked); not tightened")


# --------------------------------------------------------------------------
# 12.3 — session scoping
# --------------------------------------------------------------------------
def phase_12_3(admin):
    print()
    print("== 12.3 session scoping ==")
    base_labels = session_labels(admin)
    base_classes = classes_snapshot(admin)
    st, res = api("GET", "/students", admin, params={"perPage": 1})
    base_students = total_of(res)

    qa_id = None
    try:
        st, res = api("POST", "/meta/sessions", admin, body={
            "label": QA_SESSION_LABEL,
            "startDate": "2027-01-01",
            "endDate": "2027-12-31",
        })
        created = data_of(res) or {}
        qa_id = created.get("id")
        check("12.3.1 create session -> 201 + id/dates",
              st == 201 and qa_id and created.get("startDate") == "2027-01-01",
              f"{st} {created}")
        labels = session_labels(admin)
        check("12.3.2 session read-back on the list",
              QA_SESSION_LABEL in labels, str(labels))

        check("12.3.3 classes identical after session create",
              classes_snapshot(admin) == base_classes, "ladder changed")
        st, res = api("GET", "/students", admin, params={"perPage": 1})
        check("12.3.4 student total identical after session create",
              total_of(res) == base_students,
              f"{total_of(res)} != {base_students}")

        st, res = api("PUT", f"/meta/sessions/{qa_id}", admin, body={
            "label": f"{QA_SESSION_LABEL}B", "endDate": "2027-06-30",
        })
        updated = data_of(res) or {}
        check("12.3.5 update session -> 200 + read-back",
              st == 200 and updated.get("label") == f"{QA_SESSION_LABEL}B"
              and updated.get("endDate") == "2027-06-30",
              f"{st} {updated}")

        st, res = api("POST", "/meta/sessions", admin, body={"label": f"{QA_SESSION_LABEL}B"})
        check("12.3.6 duplicate session refused (400, backend message)",
              st == 400 and str((res or {}).get("message")) == "This session already exists.",
              f"{st} {res}")

        st, res = api("DELETE", f"/meta/sessions/{qa_id}", admin)
        check("12.3.7 delete session -> 200", st == 200, f"{st} {res}")
        qa_id = None
        labels = session_labels(admin)
        check("12.3.8 session list back to baseline labels", labels == base_labels,
              f"{labels} != {base_labels}")
        check("12.3.9 classes identical after session delete",
              classes_snapshot(admin) == base_classes, "ladder changed")
        st, res = api("GET", "/students", admin, params={"perPage": 1})
        check("12.3.10 student total identical after session delete",
              total_of(res) == base_students,
              f"{total_of(res)} != {base_students}")

        st, res = api("GET", "/meta/classes", admin)
        classes = data_of(res) or []
        check("12.3.11 class rows carry sessionId compat key read ''",
              st == 200 and classes
              and all("sessionId" in c and c.get("sessionId") == "" for c in classes),
              str(classes[:2]))
        st, res = api("GET", "/students", admin, params={"perPage": 500})
        items = items_of(res)
        check("12.3.12 student rows carry sessionId compat key read ''",
              st == 200 and items
              and all(s.get("sessionId") == "" for s in items),
              str(items[:1]))
    finally:
        if qa_id:
            st, _ = api("DELETE", f"/meta/sessions/{qa_id}", admin)
            print(f"  cleanup QA session: {st}")


# --------------------------------------------------------------------------
# 12.5 — error message passthrough
# --------------------------------------------------------------------------
def phase_12_5(admin):
    print()
    print("== 12.5 error messages ==")
    st, res = api("POST", "/meta/sessions", admin, body={"label": ""})
    check("12.5.1 empty session label -> 400 envelope message",
          st == 400 and bool((res or {}).get("message")),
          f"{st} {res}")
    st, res = login_raw("admin", "definitely-wrong-12")
    check("12.5.2 wrong password -> 400 envelope message",
          st == 400 and bool((res or {}).get("message")),
          f"{st} {res}")
    note("12.5 code-read: apiClient mirrors 400 envelope messages onto the error; "
         "views toast their own failures and main.ts keeps a global mutation fallback")


# --------------------------------------------------------------------------
# 12.6 — print feeds
# --------------------------------------------------------------------------
def phase_12_6(admin, child, superadmin):
    print()
    print("== 12.6 print feeds ==")
    qa_payment_id = None
    qa_exam_id = None
    mode0 = None
    try:
        # The QA marks cycle below needs admin entry mode (phase10/11 pattern:
        # teacher mode builds shell exams only and refuses admin entries).
        st, res = api("GET", "/system/config", admin)
        mode0 = (data_of(res) or {}).get("examEntryMode")
        if mode0 != "admin":
            st, res = api("PATCH", "/system/config", superadmin,
                          body={"examEntryMode": "admin"})
            print(f"  examEntryMode {mode0} -> admin: {st}")
        # Receipt feed (ReceiptView): an existing payment or a QA one.
        st, res = api("GET", "/payments", admin, params={"perPage": 1})
        payments = items_of(res)
        if payments:
            pid, source = payments[0].get("id"), "existing"
        else:
            st, res = api("POST", "/payments", admin, body={
                "studentId": child["id"], "amount": 200, "paid": 200,
                "paymentDate": date.today().isoformat(),
                "feeName": "QA Phase12 Receipt Fee",
            })
            pid = (data_of(res) or {}).get("id")
            qa_payment_id = pid
            source = "QA-created"
        st, res = api("GET", f"/payments/{pid}", admin)
        d = data_of(res) or {}
        check(f"12.6.1 receipt detail ({source}) -> RCP number + breakdown",
              st == 200 and str(d.get("receiptNumber", "")).startswith("RCP-")
              and isinstance(d.get("breakdown"), list),
              f"{st} {str(d)[:200]}")

        # Result sheet feed (ReportCardView / MeritListView / result card):
        # existing published exam, else a QA cycle (exam + 1 entry + publish).
        sheet = None
        st, res = api("GET", "/results", admin, params={"status": "published", "perPage": 50})
        exams = items_of(res)
        if exams:
            pk, source = exams[0].get("id"), "existing"
            st, res = api("GET", f"/results/{pk}/results", admin)
            sheet = data_of(res) or {}
        if not (sheet and sheet.get("rows")):
            st, res = api("POST", "/results", admin, body={
                "name": "QA Phase12 Exam",
                "examDate": "2098-06-15",
                "classId": child.get("classId"),
                "sectionId": "",
                "departmentId": "",
                "subjects": [{
                    "name": "QA Phase12 Subject", "fullMarks": 100, "passMarks": 33,
                    "cqFull": 100, "cqPass": 33, "mcqFull": 0, "mcqPass": 0,
                    "passRule": "separate",
                }],
            })
            exam = data_of(res) or {}
            pk = exam.get("id")
            subject_id = (exam.get("subjects") or [{}])[0].get("id")
            qa_exam_id = pk
            check("12.6.2 QA result-sheet setup (exam + 1 entry + published)",
                  st == 201 and bool(pk) and bool(subject_id)
                  and _qa_exam_cycle(admin, pk, subject_id, child),
                  f"{st} {str(exam)[:160]}")
            st, res = api("GET", f"/results/{pk}/results", admin)
            sheet = data_of(res) or {}
            source = "QA-created"
        rows = sheet.get("rows") or []
        row_ok = bool(rows) and all(
            isinstance(r.get("rank"), int) and r.get("rank") >= 1
            and isinstance(r.get("grade"), str) and isinstance(r.get("passed"), bool)
            for r in rows
        )
        check(f"12.6.3 published result sheet ({source}) -> ranked rows",
              st == 200 and isinstance(sheet.get("subjects"), list) and row_ok,
              f"{st} rows={len(rows)}")
        check("12.6.4 result sheet summary + fullMarks",
              isinstance(sheet.get("summary"), dict)
              and "passRate" in (sheet.get("summary") or {})
              and isinstance(sheet.get("fullMarks"), (int, float)),
              str(sheet.get("summary")))

        st, res = api("GET", "/routines", admin)
        check("12.6.5 routine print feed (list)",
              st == 200 and isinstance(data_of(res), list),
              f"{st}")
    finally:
        if qa_exam_id:
            st, _ = api("DELETE", f"/results/{qa_exam_id}", admin)
            print(f"  cleanup QA exam: {st}")
        if qa_payment_id:
            st, _ = api("DELETE", f"/payments/{qa_payment_id}", admin)
            print(f"  cleanup QA payment: {st}")
        if mode0 and mode0 != "admin":
            st, res = api("PATCH", "/system/config", superadmin,
                          body={"examEntryMode": mode0})
            check(f"12.6.6 examEntryMode restored to {mode0}",
                  st == 200 and (data_of(res) or {}).get("examEntryMode") == mode0,
                  f"{st} {res}")


def _qa_exam_cycle(admin, pk, subject_id, child):
    """One mark, then published — the smallest ranked sheet the UI can show."""
    st, res = api("POST", f"/results/{pk}/entries", admin, body={
        "entries": [{
            "studentId": child["id"],
            "marks": [{"subjectId": subject_id, "cq": 80}],
        }],
    })
    saved_ok = st == 200 and (data_of(res) or {}).get("saved") == 1
    st, res = api("PATCH", f"/results/{pk}", admin, body={"status": "published"})
    return saved_ok and st == 200 and (data_of(res) or {}).get("status") == "published"


# --------------------------------------------------------------------------
# 12.8 — export feeds
# --------------------------------------------------------------------------
def phase_12_8(admin):
    print()
    print("== 12.8 export feeds ==")
    st, res = api("GET", "/students", admin, params={"perPage": 500})
    items = items_of(res)
    total = total_of(res)
    check("12.8.1 students full-list feed (CSV/PDF source)",
          st == 200 and len(items) == min(total, 500),
          f"{st} n={len(items)}/{total}")
    st, res = api("GET", "/payments", admin, params={"perPage": 1})
    check("12.8.2 payments feed", st == 200 and isinstance(data_of(res), dict), f"{st}")
    st, res = api("GET", "/payments/dues", admin)
    check("12.8.3 dues list feed (CSV source)", st == 200, f"{st} {str(res)[:120]}")
    st, res = api("GET", "/ledger/summary", admin)
    check("12.8.4 accounts summary feed (CSV/PDF source)", st == 200, f"{st}")
    today = date.today()
    st, res = api("GET", "/salary/sheet-draft", admin,
                  params={"month": str(today.month), "year": str(today.year)})
    check("12.8.5 salary sheet-draft feed (monthly CSV source)",
          st == 200, f"{st} {str(res)[:120]}")
    note("12.8 code-read: all exports render client-side (utils/pdf.ts downloadCsv "
         "escaping + jsPDF letterhead); feeds above are what the buttons fetch")


def main():
    print("== setup: logins ==")
    admin = login("admin", "admin123")
    superadmin = login("superadmin", "super123")
    teacher = login("teacher", "teacher123")
    parent = login("parent", "parent123")
    STATE["tokens"] = {
        "admin": admin, "superadmin": superadmin, "teacher": teacher, "parent": parent,
    }
    print("logins ok (admin, superadmin, teacher, parent)")

    qa_acc_id = None
    try:
        st, res = api("POST", "/coaching/users", admin, body={
            "username": QA_ACC_USERNAME, "name": "QA Phase12 Accountant",
            "password": "qa12accpass", "role": "accountant",
        })
        qa_acc_id = (data_of(res) or {}).get("id")
        if st in (200, 201) and qa_acc_id:
            STATE["tokens"]["accountant"] = login(QA_ACC_USERNAME, "qa12accpass")
            print("QA accountant login ok")
        else:
            note(f"QA accountant create failed: {st} {res}")

        try:
            orm_create_monitor()
            STATE["tokens"]["monitor"] = login(QA_MONITOR_USERNAME, "qa12monpass")
            print("QA monitor login ok (ORM-created)")
        except Exception as exc:
            note(f"QA monitor setup failed: {exc!r}")

        # Parent scope child + a foreign student for the 404 probes.
        st, res = api("GET", "/students", parent, params={"perPage": 500})
        pitems = items_of(res)
        assert pitems, f"parent scope empty - demo child link missing? {st} {res}"
        child = pitems[0]

        st, res = api("GET", "/students", admin, params={"perPage": 500})
        items = items_of(res)
        foreign = next(
            (s for s in items if str(s.get("id")) not in {str(child.get("id"))}),
            None,
        )
        assert foreign is not None, "need a second student for the foreign-child probes"
        STATE["baseline"]["students_total"] = total_of(res)
        STATE["baseline"]["classes"] = classes_snapshot(admin)
        STATE["baseline"]["sessions"] = session_labels(admin)
        print(f"child={child.get('id')} foreign={foreign.get('id')} "
              f"students={STATE['baseline']['students_total']}")

        phase_0_2(admin)
        phase_12_1(admin, teacher, parent, child, foreign)
        phase_12_3(admin)
        phase_12_5(admin)
        phase_12_6(admin, child, STATE["tokens"]["superadmin"])
        phase_12_8(admin)
    finally:
        print()
        print("== cleanup / restore ==")
        # QA sessions (any label starting with the QA prefix).
        for s in sessions_of(admin):
            if str(s.get("label", "")).startswith("QA Phase12"):
                st, _ = api("DELETE", f"/meta/sessions/{s.get('id')}", admin)
                print(f"  cleanup session {s.get('label')}: {st}")
        # QA users created through the API.
        st, res = api("GET", "/coaching/users", admin)
        for u in items_of(res):
            if str(u.get("username", "")).startswith("qa_phase12"):
                st, _ = api("DELETE", f"/coaching/users/{u.get('id')}", admin)
                print(f"  cleanup user {u.get('username')}: {st}")
        orm_delete_monitor()

        base = STATE["baseline"]
        if base:
            labels = session_labels(admin)
            check("restore: session labels back to baseline",
                  labels == base["sessions"], f"{labels} != {base['sessions']}")
            check("restore: class ladder back to baseline",
                  classes_snapshot(admin) == base["classes"], "ladder changed")
            st, res = api("GET", "/students", admin, params={"perPage": 1})
            check("restore: student total back to baseline",
                  total_of(res) == base["students_total"],
                  f"{total_of(res)} != {base['students_total']}")
            st, res = api("GET", "/coaching/users", admin)
            usernames = {str(u.get("username")) for u in items_of(res)}
            check("restore: no qa_phase12 users left",
                  not any(u.startswith("qa_phase12") for u in usernames),
                  str(sorted(usernames)))

    print()
    print(f"RESULT: {PASS} passed, {FAIL} failed")
    if NOTES:
        print()
        print("NOTES / findings:")
        for n in NOTES:
            print(f"  - {n}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
