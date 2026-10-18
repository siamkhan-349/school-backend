"""Phase 11 verification (ROADMAP) — Parent & Teacher panels A–Z.

Real-server flow check for 11.1–11.5: calls exactly the endpoints the Vue
panel pages call, then reads back. QA rows are named "QA Phase11 ..." and
cleaned up in restore_all(), which also checks every captured baseline.

H17 (applied 2026-10-18) is part of the contract this script pins:
- F1: /students (list/detail/payments) and the flat /payments list are scoped
  to the linked children for the parent role; foreign children look
  nonexistent rather than readable.
- F2: the parent dashboard "Published Results" stat counts distinct exams
  from the scoped /parent/results rows; /results stays admin-only.
- F3: /leaves reads — teacher own-only, parent 403, management full.
- F4: /parent/children, /parent/dashboard, /parent/fees are gone (404).
- F5: the teacher profile is read + password change only (no self-edit).
- F6: the seeded Demo Guardian is linked to a demo child.

Usage:
    python manage.py runserver            # shell 1 (port 8000)
    python tools/phase11_check.py         # shell 2, from school_backend/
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

WEEK_SHORT = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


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
    """A 3xx stays a 3xx: removed-route probes should see the jump itself."""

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
                return resp.status, None
    except HTTPError as exc:
        raw = exc.read()
        try:
            parsed = json.loads(raw) if raw else None
        except Exception:
            parsed = None
        return exc.code, parsed


def login_raw(username, password):
    """Login without asserting — returns (status, response)."""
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


STATE = {
    "tokens": {},
    "baseline": {},
    "teacher_me": {},
    "target": {},
    "stranger": {},
    "demo_child": {},
    "exam_mode0": None,
    "exam_mode_changed": False,
    "qa_parent_user_id": None,
    "qa_payment_ids": [],
    "qa_exam_id": None,
    "qa_exam_sub_id": None,
    "qa_event_ids": [],
    "qa_routine_id": None,
    "target_payments_before": [],
}


def _django_setup():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if root not in sys.path:
        sys.path.insert(0, root)
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django

    django.setup()


def orm_cleanup_leaves():
    """QA leave rows have no API delete route (removed in the legacy batch),
    so they are removed through the ORM against the same database."""
    try:
        _django_setup()
        from staff.models import Leave

        qs = Leave.objects.filter(note__startswith="QA Phase11")
        count = qs.count()
        qs.delete()
        print(f"  ORM cleanup: {count} QA Phase11 leave row(s) removed")
        return count
    except Exception as exc:
        note(f"ORM leave cleanup failed: {exc!r} - remove QA Phase11 leaves by hand")
        return -1


# --------------------------------------------------------------------------
# 11.1 Parent dashboard composition
# --------------------------------------------------------------------------
def phase_11_1(admin, teacher, parent):
    print()
    print("== 11.1 Parent dashboard composition ==")
    st, res = api("GET", "/students", admin, params={"perPage": 500})
    items = items_of(res)
    total = total_of(res)
    check("11.1.1 admin /students perPage=500 intact",
          st == 200 and len(items) == min(total, 500), f"{st} n={len(items)}/{total}")

    demo = STATE["demo_child"]
    st, res = api("GET", "/students", parent, params={"perPage": 500})
    pitems = items_of(res)
    check("11.1.2 seeded parent /students == exactly the linked demo child (F6)",
          st == 200 and [s.get("id") for s in pitems] == [demo.get("id")],
          f"{st} ids={[s.get('id') for s in pitems][:6]}")

    row = pitems[0] if pitems else {}
    due_math = abs(
        float(row.get("dueAmount") or 0)
        - (float(row.get("totalAmount") or 0) - float(row.get("paidAmount") or 0))
    ) < 0.01
    check("11.1.3 child row: roll + classId + due == total - paid",
          bool(row.get("roll")) and bool(row.get("classId")) and due_math,
          json.dumps({k: row.get(k) for k in
                      ("id", "roll", "classId", "totalAmount", "paidAmount", "dueAmount")}))

    st, res = api("GET", "/results", parent, params={"perPage": 5})
    check("11.1.4 parent /results still 403 (F2: stat no longer reads it)",
          st == 403, f"{st}")

    st, res = api("GET", "/events", parent)
    check("11.1.5 parent /events 200 plain list",
          st == 200 and isinstance(data_of(res), list), f"{st}")

    st, res = api("GET", "/parent/results", parent, params={"studentId": demo.get("id")})
    check("11.1.6 parent /parent/results own child 200 (dashboard stat source)",
          st == 200 and isinstance(data_of(res), list), f"{st} {res}")

    st, res = api("GET", "/parent/results", parent, params={"studentId": STATE["stranger"].get("id")})
    check("11.1.7 parent /parent/results foreign child 403", st == 403, f"{st}")

    st, res = api("GET", "/students", teacher, params={"perPage": 5})
    check("11.1.8 teacher /students read intact (5 rows)",
          st == 200 and len(items_of(res)) == 5, f"{st}")

    for idx, path in enumerate(("/parent/children", "/parent/dashboard", "/parent/fees"), start=9):
        st, res = api("GET", path, parent)
        check(f"11.1.{idx} removed {path} == 404 (F4)", st == 404, f"{st}")


# --------------------------------------------------------------------------
# 11.2 Children list + child detail (F1)
# --------------------------------------------------------------------------
def phase_11_2(admin):
    print()
    print("== 11.2 Children list + child detail (F1) ==")
    qap = STATE["tokens"]["qa_parent"]
    target = STATE["target"]
    stranger = STATE["stranger"]

    st, res = api("GET", "/students", qap, params={"perPage": 500})
    rows = items_of(res)
    check("11.2.1 QA parent /students == exactly the linked child",
          st == 200 and [s.get("id") for s in rows] == [target.get("id")],
          f"{st} ids={[s.get('id') for s in rows][:6]}")

    st, res = api("GET", f"/students/{target['id']}", qap)
    child = data_of(res) or {}
    need = ("name", "roll", "classId", "totalAmount", "paidAmount", "dueAmount")
    check("11.2.2 QA parent child detail 200 + fields",
          st == 200 and all(k in child for k in need), f"{st} {sorted(child)[:12]}")

    st, res = api("GET", f"/students/{stranger['id']}", qap)
    check("11.2.3 QA parent foreign child detail 404 (F1)", st == 404, f"{st}")

    st, res = api("GET", f"/students/{stranger['id']}/payments", qap)
    st2, res2 = api("GET", f"/students/{target['id']}/payments", qap)
    check("11.2.4 QA parent payments: own 200 list, foreign 404 (F1)",
          st2 == 200 and isinstance(data_of(res2), list) and st == 404,
          f"own={st2} foreign={st}")

    st, res = api("GET", "/payments", qap, params={"perPage": 500})
    STATE["target_payments_before"] = sorted({p.get("id") for p in items_of(res)})
    check("11.2.5 QA parent flat /payments: only own children's rows (F1)",
          st == 200 and all(p.get("studentId") == target["id"] for p in items_of(res)),
          f"{st} n={len(items_of(res))}")

    # QA receipts: one for the child, one for a stranger family
    st, res = api("POST", "/payments", admin, body={
        "studentId": target["id"], "amount": 500, "paid": 500,
        "paymentDate": date.today().isoformat(), "feeName": "QA Phase11 Fee",
    })
    own_pay = data_of(res) or {}
    ok_own = st in (200, 201) and bool(own_pay.get("id"))
    if ok_own:
        STATE["qa_payment_ids"].append(own_pay["id"])
    check("11.2.6 QA payment for the child created", ok_own, f"{st} {res}")

    st, res = api("POST", "/payments", admin, body={
        "studentId": stranger["id"], "amount": 300, "paid": 300,
        "paymentDate": date.today().isoformat(), "feeName": "QA Phase11 Stranger Fee",
    })
    other_pay = data_of(res) or {}
    ok_other = st in (200, 201) and bool(other_pay.get("id"))
    if ok_other:
        STATE["qa_payment_ids"].append(other_pay["id"])
    check("11.2.7 QA payment for a stranger family created", ok_other, f"{st} {res}")

    st, res = api("GET", f"/students/{target['id']}/payments", qap)
    pay_rows = data_of(res) or []
    qa_row = next((p for p in pay_rows if p.get("id") == own_pay.get("id")), None)
    check("11.2.8 child detail payment history shows the QA receipt",
          st == 200 and qa_row is not None
          and qa_row.get("receiptNumber") == own_pay.get("receiptNumber")
          and float(qa_row.get("paid") or 0) == 500,
          f"{st} {json.dumps(qa_row)[:200] if qa_row else pay_rows[:2]}")

    st, res = api("GET", "/payments", qap, params={"perPage": 500})
    after_rows = items_of(res)
    ids = {p.get("id") for p in after_rows}
    check("11.2.9 QA parent flat /payments keeps scope: own row yes, stranger row no (F1)",
          st == 200 and own_pay.get("id") in ids and other_pay.get("id") not in ids
          and all(p.get("studentId") == target["id"] for p in after_rows),
          f"{st} ids={sorted(str(i) for i in ids)[:6]}")

    st, res = api("GET", "/payments", admin, params={"perPage": 500})
    admin_ids = {p.get("id") for p in items_of(res)}
    check("11.2.10 admin flat /payments still sees both QA rows",
          own_pay.get("id") in admin_ids and other_pay.get("id") in admin_ids, f"{st}")


# --------------------------------------------------------------------------
# 11.3 Tabs: routine / results / events / fees
# --------------------------------------------------------------------------
def phase_11_3(admin, teacher):
    print()
    print("== 11.3 Tabs: routine / results / events / fees ==")
    qap = STATE["tokens"]["qa_parent"]
    target = STATE["target"]
    me = STATE["teacher_me"]
    today_name = WEEK_SHORT[date.today().weekday()]

    st, res = api("GET", "/meta/subjects", admin, params={"unitId": target.get("classId")})
    subjects = data_of(res) or []
    subject_label = (subjects[0] or {}).get("label") if subjects else ""
    check("11.3.1 target class has a subject", bool(subject_label), str(subjects[:1]))

    st, res = api("POST", "/routines", admin, body={
        "unitId": target.get("classId"),
        "batchId": target.get("sectionId") or "",
        "day": today_name,
        "startTime": "09:00",
        "endTime": "09:45",
        "room": "QA Room 11",
        "routineType": "class",
        "status": "active",
        "subjects": [subject_label],
        "teacherId": me.get("id"),
    })
    routine_data = data_of(res)
    # The routine create endpoint always answers with a list (batch-capable).
    routine = routine_data[0] if isinstance(routine_data, list) and routine_data else (
        routine_data if isinstance(routine_data, dict) else {}
    )
    ok_routine = st in (200, 201) and bool(routine.get("id"))
    if ok_routine:
        STATE["qa_routine_id"] = routine["id"]
    check("11.3.2 QA routine created", ok_routine, f"{st} {res}")

    st, res = api("GET", "/routines", qap, params={
        "classId": target.get("classId"),
        "sectionId": target.get("sectionId"),
        "routineType": "class",
    })
    rows = data_of(res) or []
    qa_row = next((r for r in rows if r.get("id") == STATE.get("qa_routine_id")), None)
    check("11.3.3 parent routine view call returns the QA routine",
          st == 200 and qa_row is not None, f"{st} rows={len(rows)} n={len(rows)}")
    check("11.3.4 routine row carries subject/teacher/room/day/time",
          bool(qa_row) and qa_row.get("subjectLabel") == subject_label
          and qa_row.get("teacherName") == me.get("name")
          and qa_row.get("room") == "QA Room 11"
          and qa_row.get("day") == today_name
          and qa_row.get("startTime") == "09:00 AM",
          json.dumps(qa_row)[:250] if qa_row else "missing")

    st, res = api("GET", "/routines", teacher)
    trs = data_of(res) or []
    me_id = me.get("id")
    my_today = [
        r for r in trs
        if r.get("status") == "active" and me_id and me_id in (r.get("teacherIds") or [])
        and r.get("day") == today_name
    ]
    check("11.3.5 teacher dashboard today-set includes the QA routine",
          any(r.get("id") == STATE.get("qa_routine_id") for r in my_today),
          f"today={len(my_today)}")

    # --- results tab (exam cycle)
    st, res = api("POST", "/results", admin, body={
        "name": "QA Phase11 Exam",
        "examDate": "2098-06-15",
        "classId": target.get("classId"),
        "sectionId": "",
        "departmentId": "",
        "subjects": [{
            "name": subject_label, "fullMarks": 100, "passMarks": 33,
            "cqFull": 100, "cqPass": 33, "mcqFull": 0, "mcqPass": 0, "passRule": "separate",
        }],
    })
    exam = data_of(res) or {}
    ok_exam = st == 201 and bool(exam.get("id")) and bool(exam.get("subjects"))
    if ok_exam:
        STATE["qa_exam_id"] = exam["id"]
        STATE["qa_exam_sub_id"] = exam["subjects"][0]["id"]
    check("11.3.6 QA exam created", ok_exam, f"{st} {res}")

    st, res = api("POST", f"/results/{STATE.get('qa_exam_id')}/entries", admin, body={
        "entries": [{
            "studentId": target.get("id"),
            "marks": [{"subjectId": STATE.get("qa_exam_sub_id"), "cq": 80}],
        }]
    })
    check("11.3.7 QA marks saved (saved=1)",
          st == 200 and (data_of(res) or {}).get("saved") == 1, f"{st} {res}")

    st, res = api("GET", "/parent/results", qap, params={"studentId": target.get("id")})
    check("11.3.8 draft exam hidden from the parent results tab",
          st == 200 and data_of(res) == [], f"{st} {res}")

    st, res = api("PATCH", f"/results/{STATE.get('qa_exam_id')}", admin, body={"status": "published"})
    check("11.3.9 exam published",
          st == 200 and (data_of(res) or {}).get("status") == "published", f"{st}")

    st, res = api("GET", "/parent/results", qap, params={"studentId": target.get("id")})
    rrows = data_of(res) or []
    r0 = rrows[0] if rrows else {}
    check("11.3.10 parent results tab: 1 published row with marks",
          st == 200 and len(rrows) == 1
          and r0.get("examName") == "QA Phase11 Exam"
          and r0.get("subjectName") == subject_label
          and float(r0.get("marksObtained") or 0) == 80
          and float(r0.get("fullMarks") or 0) == 100
          and r0.get("passed") is True and bool(r0.get("grade")),
          json.dumps(r0)[:250])

    distinct = {r.get("examId") for r in rrows}
    check("11.3.11 dashboard stat source: distinct examIds == 1 (F2)",
          len(distinct) == 1, str(distinct))

    st, res = api("DELETE", f"/results/{STATE.get('qa_exam_id')}", admin)
    st2, res2 = api("GET", "/parent/results", qap, params={"studentId": target.get("id")})
    check("11.3.12 exam deleted -> parent rows + stat back to 0",
          st in (200, 204) and st2 == 200 and data_of(res2) == [], f"del={st} read={st2}")
    STATE["qa_exam_id"] = None

    # --- events tab
    st, res = api("POST", "/events", admin, body={
        "title": "QA Phase11 Draft", "description": "QA draft", "eventDate": "2098-12-01",
        "type": "event", "audience": "all",
    })
    draft = data_of(res) or {}
    ok_draft = st == 201 and bool(draft.get("id"))
    if ok_draft:
        STATE["qa_event_ids"].append(draft["id"])
    check("11.3.13 QA draft event created (defaults to draft)",
          ok_draft and draft.get("status") == "draft", f"{st} {res}")

    st, res = api("POST", "/events", admin, body={
        "title": "QA Phase11 Notice", "description": "QA published", "eventDate": "2098-12-02",
        "type": "notice", "audience": "all",
    })
    pub = data_of(res) or {}
    ok_pub = st == 201 and bool(pub.get("id"))
    st_p = None
    if ok_pub:
        STATE["qa_event_ids"].append(pub["id"])
        st_p, res_p = api("PATCH", f"/events/{pub['id']}", admin, body={"status": "published"})
    check("11.3.14 QA notice created + published", ok_pub and st_p == 200, f"{st} {res}")

    st, res = api("GET", "/events", qap)
    ev_rows = data_of(res) or []
    ev_ids = {e.get("id") for e in ev_rows}
    check("11.3.15 parent events tab: published visible, draft hidden",
          st == 200 and pub.get("id") in ev_ids and draft.get("id") not in ev_ids,
          f"{st} n={len(ev_rows)}")

    for eid in list(STATE["qa_event_ids"]):
        st, res = api("DELETE", f"/events/{eid}", admin)
        print(f"  cleanup QA event {eid}: {st}")
    STATE["qa_event_ids"] = []

    # --- fees tab math
    st, res = api("GET", f"/students/{target.get('id')}", qap)
    child = data_of(res) or {}
    st2, res2 = api("GET", f"/students/{target.get('id')}/payments", qap)
    pays = data_of(res2) or []
    qa_pay = next((p for p in pays if p.get("id") in STATE["qa_payment_ids"]), None)
    due_math = abs(
        float(child.get("dueAmount") or 0)
        - (float(child.get("totalAmount") or 0) - float(child.get("paidAmount") or 0))
    ) < 0.01
    check("11.3.16 fees tab: totals consistent + QA receipt listed",
          st == 200 and due_math and qa_pay is not None
          and str(qa_pay.get("receiptNumber") or "").startswith("RCP-"),
          f"{st} pay={(qa_pay or {}).get('receiptNumber')}")


# --------------------------------------------------------------------------
# 11.4 Teacher dashboard + leaves (F3)
# --------------------------------------------------------------------------
def phase_11_4(admin, teacher):
    print()
    print("== 11.4 Teacher dashboard + leaves (F3) ==")
    qap = STATE["tokens"]["qa_parent"]
    me = STATE["teacher_me"]

    st, res = api("GET", "/teachers/me", teacher)
    prof = data_of(res) or {}
    check("11.4.1 teacher /teachers/me 200 + profile",
          st == 200 and prof.get("id") == me.get("id") and bool(prof.get("name")),
          f"{st} {sorted(prof)[:10]}")

    st, res = api("GET", "/meta/classes", teacher)
    classes = data_of(res) or []
    check("11.4.2 teacher /meta/classes intact",
          st == 200 and len(classes) >= 10
          and any(c.get("id") == STATE["target"].get("classId") for c in classes),
          f"{st} n={len(classes)}")

    st, res = api("GET", "/teachers", admin, params={"perPage": 500})
    others = [t for t in items_of(res) if t.get("id") != me.get("id")]
    other_teacher = others[0] if others else None
    check("11.4.3 another teacher exists for the scope check",
          other_teacher is not None, f"n={len(others)}")

    foreign = {}
    if other_teacher:
        st, res = api("POST", "/leaves", admin, body={
            "teacherId": other_teacher.get("id"), "type": "casual",
            "startDate": date.today().isoformat(), "endDate": date.today().isoformat(),
            "note": "QA Phase11 foreign leave",
        })
        foreign = data_of(res) or {}
    check("11.4.4 admin filed the foreign QA leave",
          other_teacher is None or (st == 201 and bool(foreign.get("id"))), f"{st} {res}")

    st, res = api("POST", "/leaves", teacher, body={
        "teacherId": me.get("id"), "type": "sick",
        "startDate": date.today().isoformat(), "endDate": date.today().isoformat(),
        "note": "QA Phase11 own leave",
    })
    own = data_of(res) or {}
    check("11.4.5 teacher filed their own QA leave", st == 201 and bool(own.get("id")), f"{st} {res}")

    st, res = api("GET", "/leaves", teacher, params={"perPage": 500})
    rows = items_of(res)
    ids = {r.get("id") for r in rows}
    check("11.4.6 teacher /leaves: own QA row only (F3)",
          st == 200 and own.get("id") in ids and foreign.get("id") not in ids
          and all(r.get("teacherId") == me.get("id") for r in rows),
          f"{st} n={len(rows)}")

    if other_teacher:
        st, res = api("GET", "/leaves", teacher,
                      params={"teacherId": other_teacher.get("id"), "perPage": 500})
    check("11.4.7 teacher cannot name their way to another teacher's leaves",
          st == 200 and items_of(res) == [], f"{st} {res}")

    st, res = api("GET", "/leaves", qap, params={"perPage": 500})
    check("11.4.8 parent /leaves 403 (F3)", st == 403, f"{st}")

    st, res = api("GET", "/leaves", admin, params={"perPage": 500})
    ad_ids = {r.get("id") for r in items_of(res)}
    check("11.4.9 management /leaves still sees everyone's",
          st == 200 and own.get("id") in ad_ids and (other_teacher is None or foreign.get("id") in ad_ids),
          f"{st} n={len(ad_ids)}")

    pending = [r for r in rows if r.get("status") == "pending" and r.get("teacherId") == me.get("id")]
    check("11.4.10 teacher dashboard pending-leaves math >= 1", len(pending) >= 1, f"n={len(pending)}")

    if STATE.get("qa_routine_id"):
        st, res = api("DELETE", f"/routines/{STATE['qa_routine_id']}", admin)
        print(f"  cleanup QA routine: {st}")
        STATE["qa_routine_id"] = None


# --------------------------------------------------------------------------
# 11.5 Teacher profile read + password change (F5)
# --------------------------------------------------------------------------
def phase_11_5(admin, teacher):
    print()
    print("== 11.5 Teacher profile read + password change (F5) ==")
    qap = STATE["tokens"]["qa_parent"]
    me = STATE["teacher_me"]

    st, res = api("PUT", f"/teachers/{me.get('id')}", teacher, body={"phone": "01700000000"})
    check("11.5.1 teacher self-edit refused (profile is read-only, F5)",
          st == 403, f"{st} {res}")

    st, res = api("PUT", "/auth/change-password", qap, body={
        "currentPassword": "qa11pass", "newPassword": "qa11newpass",
    })
    check("11.5.2 password change 200", st == 200, f"{st} {res}")

    st_old, _ = login_raw("qa_phase11_parent", "qa11pass")
    st_new, res_new = login_raw("qa_phase11_parent", "qa11newpass")
    check("11.5.3 old password rejected / new password logs in",
          st_old in (400, 401) and st_new == 200 and bool((res_new or {}).get("access")),
          f"old={st_old} new={st_new}")

    st, res = api("PUT", "/auth/change-password", qap, body={
        "currentPassword": "definitely-wrong", "newPassword": "qa11-newer-pass",
    })
    check("11.5.4 wrong current password -> 400", st == 400, f"{st} {res}")

    st, res = api("PUT", "/auth/change-password", qap, body={
        "currentPassword": "qa11newpass", "newPassword": "abc",
    })
    check("11.5.5 short new password -> 400", st == 400, f"{st} {res}")


# --------------------------------------------------------------------------
# Restore + cleanup
# --------------------------------------------------------------------------
def restore_all():
    print()
    print("== restore & cleanup ==")
    admin = STATE["tokens"].get("admin")

    for pid in list(STATE["qa_payment_ids"]):
        st, res = api("DELETE", f"/payments/{pid}", admin)
        print(f"  cleanup QA payment {pid}: {st}")
    STATE["qa_payment_ids"] = []

    if STATE.get("qa_exam_id"):
        st, res = api("DELETE", f"/results/{STATE['qa_exam_id']}", admin)
        print(f"  cleanup QA exam {STATE['qa_exam_id']}: {st}")
        STATE["qa_exam_id"] = None

    for eid in list(STATE["qa_event_ids"]):
        st, res = api("DELETE", f"/events/{eid}", admin)
        print(f"  cleanup QA event {eid}: {st}")
    STATE["qa_event_ids"] = []

    if STATE.get("qa_routine_id"):
        st, res = api("DELETE", f"/routines/{STATE['qa_routine_id']}", admin)
        print(f"  cleanup QA routine {STATE['qa_routine_id']}: {st}")
        STATE["qa_routine_id"] = None

    # Safety net: a crashed earlier run may have saved a QA routine before its
    # id could be recorded here.
    st, res = api("GET", "/routines", admin)
    for row in data_of(res) or []:
        if row.get("room") == "QA Room 11":
            st2, _ = api("DELETE", f"/routines/{row.get('id')}", admin)
            print(f"  cleanup leftover QA routine {row.get('id')}: {st2}")

    # Put the exam entry mode back exactly as it was found.
    if STATE.get("exam_mode_changed"):
        superadmin = STATE["tokens"].get("superadmin")
        st, res = api("PATCH", "/system/config", superadmin,
                      body={"examEntryMode": STATE.get("exam_mode0")})
        check(
            f"restore: examEntryMode back to {STATE.get('exam_mode0')}",
            st == 200 and (data_of(res) or {}).get("examEntryMode") == STATE.get("exam_mode0"),
            f"{st} {res}",
        )

    orm_cleanup_leaves()

    if STATE.get("qa_parent_user_id"):
        st, res = api("DELETE", f"/coaching/users/{STATE['qa_parent_user_id']}", admin)
        print(f"  cleanup QA parent login: {st}")
        STATE["qa_parent_user_id"] = None

    base = STATE["baseline"]

    st, res = api("GET", "/students", admin, params={"perPage": 1})
    check("restore: student total back to baseline",
          total_of(res) == base["students"], f"{total_of(res)} != {base['students']}")

    st, res = api("GET", "/payments", admin, params={"perPage": 1})
    check("restore: payment total back to baseline",
          total_of(res) == base["payments"], f"{total_of(res)} != {base['payments']}")

    target = STATE.get("target") or {}
    if target.get("id"):
        st, res = api("GET", f"/students/{target['id']}/payments", admin)
        ids = sorted(str(p.get("id")) for p in (data_of(res) or []))
        check("restore: child's payment history back to baseline",
              ids == sorted(str(i) for i in STATE.get("target_payments_before", [])),
              f"{ids[:6]} != {STATE.get('target_payments_before', [])[:6]}")

    st, res = api("GET", "/results", admin, params={"perPage": 1})
    check("restore: exam total back to baseline",
          total_of(res) == base["exams"], f"{total_of(res)} != {base['exams']}")

    st, res = api("GET", "/leaves", admin, params={"perPage": 1})
    check("restore: leave total back to baseline",
          total_of(res) == base["leaves"], f"{total_of(res)} != {base['leaves']}")

    st, res = api("GET", "/routines", admin)
    check("restore: routine total back to baseline",
          len(data_of(res) or []) == base["routines"], f"{len(data_of(res) or [])} != {base['routines']}")

    st, res = api("GET", "/events", admin)
    check("restore: event total back to baseline",
          len(data_of(res) or []) == base["events"], f"{len(data_of(res) or [])} != {base['events']}")

    st, res = api("GET", "/coaching/users", admin)
    usernames = {u.get("username") for u in items_of(res)}
    check("restore: QA parent login removed", "qa_phase11_parent" not in usernames,
          str(sorted(str(u) for u in usernames)[:6]))


def main():
    admin = login("admin", "admin123")
    superadmin = login("superadmin", "super123")
    teacher = login("teacher", "teacher123")
    parent = login("parent", "parent123")
    STATE["tokens"] = {
        "admin": admin, "superadmin": superadmin, "teacher": teacher, "parent": parent,
    }
    print("logins ok (admin, superadmin, teacher, parent)")

    st, res = api("GET", "/teachers/me", teacher)
    STATE["teacher_me"] = data_of(res) or {}
    assert st == 200 and STATE["teacher_me"].get("id"), (
        f"teacher profile not linked: {st} {res}"
    )
    print(f"teacher linked: {STATE['teacher_me'].get('name')} ({STATE['teacher_me'].get('id')})")

    base = {}
    st, res = api("GET", "/students", admin, params={"perPage": 1})
    base["students"] = total_of(res)
    st, res = api("GET", "/payments", admin, params={"perPage": 1})
    base["payments"] = total_of(res)
    st, res = api("GET", "/results", admin, params={"perPage": 1})
    base["exams"] = total_of(res)
    st, res = api("GET", "/leaves", admin, params={"perPage": 1})
    base["leaves"] = total_of(res)
    st, res = api("GET", "/routines", admin)
    base["routines"] = len(data_of(res) or [])
    st, res = api("GET", "/events", admin)
    base["events"] = len(data_of(res) or [])
    STATE["baseline"] = base
    print(f"baselines: {json.dumps(base)}")

    st, res = api("GET", "/students", admin, params={"perPage": 500})
    items = items_of(res)
    active = sorted(
        [s for s in items if s.get("status") == "active" and str(s.get("id", "")).isdigit()],
        key=lambda s: int(s["id"]),
    )
    assert len(active) >= 2, "need at least two active students for the scope checks"
    STATE["target"] = active[0]
    STATE["stranger"] = active[1]
    STATE["demo_child"] = active[0]

    # The school-side exam cycle below posts marks straight through
    # /results/<id>/entries, which only the admin entry mode supports. In
    # teacher mode the create makes pending (fullMarks 0) rows instead and
    # publishing stays blocked until a subject teacher fills them — so switch
    # for the cycle and put the original mode back in restore_all().
    st, res = api("GET", "/system/config", superadmin)
    cfg = data_of(res) or {}
    STATE["exam_mode0"] = cfg.get("examEntryMode") or "admin"
    if STATE["exam_mode0"] != "admin":
        st, res = api("PATCH", "/system/config", superadmin, body={"examEntryMode": "admin"})
        changed = st == 200 and (data_of(res) or {}).get("examEntryMode") == "admin"
        STATE["exam_mode_changed"] = changed
        check(
            f"setup: examEntryMode switched to admin for the exam cycle (was {STATE['exam_mode0']})",
            changed, f"{st} {res}",
        )

    try:
        st, res = api("POST", "/coaching/users", admin, body={
            "username": "qa_phase11_parent", "name": "QA Phase11 Guardian",
            "password": "qa11pass", "role": "parent",
            "children": [STATE["target"]["id"]],
        })
        assert st in (200, 201) and isinstance(data_of(res), dict), (
            f"QA parent create failed: {st} {res}"
        )
        STATE["qa_parent_user_id"] = (data_of(res) or {}).get("id")
        STATE["tokens"]["qa_parent"] = login("qa_phase11_parent", "qa11pass")
        print("QA parent login ok")

        phase_11_1(admin, teacher, parent)
        phase_11_2(admin)
        phase_11_3(admin, teacher)
        phase_11_4(admin, teacher)
        phase_11_5(admin, teacher)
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


if __name__ == "__main__":
    raise SystemExit(main())
