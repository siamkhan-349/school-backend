"""Phase 6 verification (ROADMAP) — Fees & Payments + 3.4/3.12 admit flow.

Every flow runs through the exact endpoint the Vue page calls, inside a
throwaway QA sandbox, so the real school data never changes: 15 real classes,
102 real students and the empty real fee catalog stay exactly as they are.
The sandbox is a "QA Phase6 Class" + "QA F6 Dept" + section + subject + one
student (+ a linked parent login); everything is removed in `finally`
(payments -> parent user -> student -> subject -> fee items -> class) and
restore checks re-read the baselines.

Rows covered:
  6.1  FeeStructureView   -> GET /fees/catalog/overview, GET/PUT/DELETE /fees/catalog
                             (bulk save, single add, edit modal, active toggle)
  6.2  FeeStructureSetupView -> PUT dept scope, dept-scope read-back
  6.3  dept merge rule    -> GET /fees/catalog?merged=true (dept wins per name)
  6.4  FeeCollectView     -> POST /payments (multi-head breakdown + partial + 400)
  6.5  FeeDuesView + generate button -> POST /fees/catalog/generate-dues,
                             GET /payments/dues (idempotency + month-1st accrual)
  6.6  PaymentsView + ReceiptView -> GET /payments (search/type/status/date/order),
                             GET /payments/<id> receipt read-back
  6.7  PaymentBulkView    -> POST /payments/bulk (created + row error)
  6.9  student totals     -> POST/GET/PUT /students (total/paid/due + fallback)
  6.10 ParentFeesView     -> parent login: GET /students scope,
                             GET /payments?studentId, foreign child 404
  3.4  StudentAdmitView payment step -> merged catalog fetch + POST /students
                             (feeDues snapshot + feeBreakdown + totalAmount)
  3.12 admit form E2E with fee + guardian + subject (user-approved scope:
                             QA student; the 102 ORM-seeded rows stay untouched
                             until the real fee chart arrives, then edit path)

Usage:
    python manage.py runserver            # shell 1 (port 8000)
    python tools/phase6_check.py          # shell 2, from school_backend/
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

QA_CLASS_LABEL = "QA Phase6 Class"
QA_SECTION_LABEL = "QA-F6"
QA_DEPT_LABEL = "QA F6 Dept"
QA_SUBJECT_LABEL = "QA F6 Subject"
QA_STUDENT_NAME = "QA Phase6 Student"
QA_PARENT_USERNAME = "qa_phase6_parent"
QA_PARENT_PASSWORD = "qa6parent123"
QA_PARENT_PHONE = "01965000606"

ADMISSION = ("QA F6 Admission", 1000.0, 0)
TUITION = ("QA F6 Tuition", 500.0, 30)
SHARED = ("QA F6 Shared", 100.0, 0)
EXAM = ("QA F6 Exam", 300.0, 0)
EXAM_EDITED = 350.0
DEPT_SHARED = ("QA F6 Shared", 250.0, 0)
DEPT_LAB = ("QA F6 Lab", 200.0, 0)

STATE = {"admin": None, "parent": None, "baseline": {}, "qa": {},
         "payment_ids": []}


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


def scope_rows(admin, class_id, dept_id=None, merged=False):
    params = {"classId": class_id}
    if dept_id:
        params["departmentId"] = dept_id
    if merged:
        params["merged"] = "true"
    st, res = api("GET", "/fees/catalog", admin, params=params)
    return st, items_of(res)


def student_detail(token, sid):
    st, res = api("GET", f"/students/{sid}", token)
    return st, (data_of(res) or {})


def month_firsts_until(last_for, as_of):
    """Mirror finance.cycle: monthly (30d) fees accrue on month 1sts > last_for."""
    dates = []
    year, month = last_for.year, last_for.month
    for _ in range(36):
        if month == 12:
            year, month = year + 1, 1
        else:
            month += 1
        first = date(year, month, 1)
        if first > as_of:
            break
        dates.append(first)
    return dates


def snapshot(admin):
    base = STATE["baseline"]
    st, res = api("GET", "/meta/classes", admin)
    base["classes"] = sorted(
        (r.get("id"), r.get("label")) for r in items_of(res)
    )
    st, res = api("GET", "/students", admin, params={"perPage": 1})
    base["students_total"] = total_of(res)
    st, res = api("GET", "/fees/catalog/overview", admin)
    base["catalog"] = len(items_of(res))
    st, res = api("GET", "/payments", admin, params={"perPage": 1})
    base["payments"] = total_of(res)
    st, res = api("GET", "/ledger", admin)
    base["ledger"] = len(items_of(res))
    st, res = api("GET", "/payments/dues", admin)
    base["dues"] = len(items_of(res))
    st, res = api("GET", "/payment-methods", admin)
    base["methods"] = sorted(str(m.get("id")) for m in items_of(res))
    st, res = api("GET", "/students", admin, params={"perPage": 5})
    rows = items_of(res)
    base["real_student"] = rows[0].get("id") if rows else ""


def run(admin):
    qa = STATE["qa"]

    # ---------------- sandbox: QA class / section / dept ----------------
    print()
    print("== sandbox: QA class + section + department ==")
    st, res = api("POST", "/meta/classes", admin, body={
        "label": QA_CLASS_LABEL,
        "sections": [QA_SECTION_LABEL],
        "departments": [QA_DEPT_LABEL],
        "startTime": "09:00",
        "endTime": "13:00",
    })
    qa["class_id"] = (data_of(res) or {}).get("id")
    check("sandbox: QA class created", st == 201 and qa["class_id"], f"{st} {res}")
    if not qa["class_id"]:
        raise RuntimeError("QA class missing - aborting")

    st, res = api("GET", "/meta/sections", admin, params={"classId": qa["class_id"]})
    qa["section_id"] = next(
        (s.get("id") for s in items_of(res) if s.get("label") == QA_SECTION_LABEL),
        None,
    )
    st, res = api("GET", "/meta/departments", admin, params={"classId": qa["class_id"]})
    qa["dept_id"] = next(
        (d.get("id") for d in items_of(res) if d.get("label") == QA_DEPT_LABEL),
        None,
    )
    check("sandbox: section + department ids resolved",
          bool(qa["section_id"] and qa["dept_id"]),
          f"{qa['section_id']} {qa['dept_id']}")
    if not (qa["section_id"] and qa["dept_id"]):
        raise RuntimeError("QA section/department missing - aborting")

    st, res = api("POST", "/meta/subjects", admin, body={
        "classId": qa["class_id"], "label": QA_SUBJECT_LABEL, "departmentId": None,
    })
    qa["subject_id"] = (data_of(res) or {}).get("id")
    check("sandbox: QA subject created (academics screen)",
          st == 201 and qa["subject_id"], f"{st} {res}")
    st, res = api("GET", "/meta/subjects", admin, params={"classId": qa["class_id"]})
    labels = {s.get("label") for s in items_of(res)}
    check("sandbox: subject read-back (the admit form's subject fetch)",
          st == 200 and QA_SUBJECT_LABEL in labels, f"{st} {labels}")

    # ---------------- 6.1 FeeStructureView ----------------
    print()
    print("== 6.1 FeeStructureView (catalog list / single add / edit) ==")
    st, res = api("PUT", "/fees/catalog", admin, body={
        "classId": qa["class_id"], "departmentId": None,
        "fees": [
            {"name": ADMISSION[0], "amount": ADMISSION[1], "cycleDays": ADMISSION[2]},
            {"name": TUITION[0], "amount": TUITION[1], "cycleDays": TUITION[2]},
            {"name": SHARED[0], "amount": SHARED[1], "cycleDays": SHARED[2]},
        ],
    })
    check("6.1.1 bulk save class fees (3 rows) -> 200 + echo",
          st == 200 and len(items_of(res)) == 3, f"{st} {res}")

    st, rows = scope_rows(admin, qa["class_id"])
    by = {r["name"]: r for r in rows}
    check("6.1.2 class-scope read-back has the 3 fees",
          st == 200 and set(by) == {ADMISSION[0], TUITION[0], SHARED[0]}, str(rows))
    check("6.1.3 amounts + cycleDays stored (Tuition recurring 30d, others one-time)",
          by.get(TUITION[0], {}).get("amount") == 500.0
          and by.get(TUITION[0], {}).get("cycleDays") == 30
          and by.get(ADMISSION[0], {}).get("cycleDays") == 0, str(rows))


    def put_class(fees):
        return api("PUT", "/fees/catalog", admin, body={
            "classId": qa["class_id"], "departmentId": None, "fees": fees,
        })

    put_base = [
        {"id": r["id"], "name": r["name"], "amount": r["amount"],
         "cycleDays": r["cycleDays"], "isActive": True}
        for r in rows
    ]
    st, res = put_class(put_base + [
        {"name": EXAM[0], "amount": EXAM[1], "cycleDays": EXAM[2]},
    ])
    st, rows = scope_rows(admin, qa["class_id"])
    by = {r["name"]: r for r in rows}
    check("6.1.4 Single Fee Add (bare name) -> catalog grows to 4",
          st == 200 and EXAM[0] in by and len(rows) == 4, f"{st} {rows}")

    exam_id = by[EXAM[0]]["id"]
    put_base = [
        {"id": r["id"], "name": r["name"], "amount": r["amount"],
         "cycleDays": r["cycleDays"], "isActive": True}
        for r in rows
    ]
    for fee in put_base:
        if fee["id"] == exam_id:
            fee["amount"] = EXAM_EDITED
    st, res = put_class(put_base)
    st, rows = scope_rows(admin, qa["class_id"])
    by = {r["name"]: r for r in rows}
    check("6.1.5 edit fee modal: Exam 300 -> 350 persisted",
          st == 200 and by.get(EXAM[0], {}).get("amount") == EXAM_EDITED,
          f"{st} {rows}")

    st, ov = api("GET", "/fees/catalog/overview", admin)
    qa_ov = [r for r in items_of(ov) if str(r.get("name", "")).startswith("QA F6")]
    check("6.1.6 overview lists the QA class's 4 active fees",
          st == 200 and len(qa_ov) == 4, f"{st} {qa_ov}")

    put_rows = [
        {"id": r["id"], "name": r["name"], "amount": r["amount"],
         "cycleDays": r["cycleDays"], "isActive": r["id"] != exam_id}
        for r in rows
    ]
    st, res = put_class(put_rows)
    st, ov = api("GET", "/fees/catalog/overview", admin)
    ov_names = {r.get("name") for r in items_of(ov) if str(r.get("name", "")).startswith("QA F6")}
    check("6.1.7 inactive fee drops off the overview",
          st == 200 and EXAM[0] not in ov_names, f"{st} {sorted(ov_names)}")
    st, rows = scope_rows(admin, qa["class_id"])
    exam_row = next((r for r in rows if r["name"] == EXAM[0]), {})
    check("6.1.8 class scope still lists it with isActive=false",
          st == 200 and exam_row.get("isActive") is False, str(exam_row))

    put_rows = [
        {"id": r["id"], "name": r["name"], "amount": r["amount"],
         "cycleDays": r["cycleDays"], "isActive": True}
        for r in rows
    ]
    st, res = put_class(put_rows)
    st, ov = api("GET", "/fees/catalog/overview", admin)
    ov_names = {r.get("name") for r in items_of(ov) if str(r.get("name", "")).startswith("QA F6")}
    check("6.1.9 re-activate brings it back to the overview",
          st == 200 and EXAM[0] in ov_names and len(ov_names) == 4,
          f"{st} {sorted(ov_names)}")

    # ---------------- 6.2 FeeStructureSetupView ----------------
    print()
    print("== 6.2 FeeStructureSetupView (department scope) ==")
    st, res = api("PUT", "/fees/catalog", admin, body={
        "classId": qa["class_id"], "departmentId": qa["dept_id"],
        "fees": [
            {"name": DEPT_SHARED[0], "amount": DEPT_SHARED[1], "cycleDays": DEPT_SHARED[2]},
            {"name": DEPT_LAB[0], "amount": DEPT_LAB[1], "cycleDays": DEPT_LAB[2]},
        ],
    })
    check("6.2.1 dept-scope bulk save -> 200", st == 200, f"{st} {res}")
    st, dept_rows = scope_rows(admin, qa["class_id"], qa["dept_id"])
    check("6.2.2 dept scope read-back = its own rows only",
          st == 200 and {r["name"] for r in dept_rows} == {DEPT_SHARED[0], DEPT_LAB[0]},
          str(dept_rows))

    # ---------------- 6.3 dept merge rule ----------------
    print()
    print("== 6.3 merged catalog (dept wins per name) ==")
    st, merged = scope_rows(admin, qa["class_id"], qa["dept_id"], merged=True)
    mb = {r["name"]: r for r in merged}
    check("6.3.1 merged catalog = 5 names (class-common + dept)",
          st == 200 and set(mb) == {ADMISSION[0], TUITION[0], SHARED[0], DEPT_LAB[0], EXAM[0]},
          f"{st} {sorted(mb)}")
    check("6.3.2 dept row wins on the Shared collision (250, dept id)",
          mb.get(SHARED[0], {}).get("amount") == 250.0
          and mb.get(SHARED[0], {}).get("departmentId") == qa["dept_id"]
          and mb.get(ADMISSION[0], {}).get("departmentId") is None,
          str(mb.get(SHARED[0])))
    check("6.3.3 class-common rows survive the merge (Tuition 500 / Exam 350)",
          mb.get(TUITION[0], {}).get("amount") == 500.0
          and mb.get(EXAM[0], {}).get("amount") == EXAM_EDITED, str(mb))

    # ---------------- 3.4 admit payment step ----------------
    print()
    print("== 3.4 StudentAdmitView payment step ==")
    st, res = api("GET", "/fees/catalog", admin, params={
        "classId": qa["class_id"], "departmentId": qa["dept_id"], "merged": "true",
    })
    admit_rows = [
        r for r in items_of(res)
        if r.get("isActive") and float(r.get("amount") or 0) > 0
    ]
    admit_total = round(sum(float(r["amount"]) for r in admit_rows), 2)
    check("3.4.1 admit fee section = merged active catalog (exact UI call)",
          st == 200 and len(admit_rows) == 5 and admit_total == 2300.0,
          f"{st} n={len(admit_rows)} total={admit_total}")
    fee_ids = {r["name"]: r["id"] for r in admit_rows}

    fee_dues = [
        {"name": r["name"], "amount": float(r["amount"]), "dueFor": "",
         "source": "admission", "feeItemId": r["id"]}
        for r in admit_rows
    ]
    st, res = api("POST", "/students", admin, body={
        "name": QA_STUDENT_NAME, "gender": "male", "roll": "901",
        "classId": qa["class_id"], "sectionId": qa["section_id"],
        "departmentId": qa["dept_id"],
        "guardianName": "QA Phase6 Guardian", "guardianPhone": QA_PARENT_PHONE,
        "address": "QA sandbox row",
        "subjects": [QA_SUBJECT_LABEL],
        "feeDues": fee_dues,
        "feeBreakdown": {r["name"]: float(r["amount"]) for r in admit_rows},
        "totalAmount": admit_total,
        "status": "active",
    })
    d = data_of(res) or {}
    qa["student_id"] = d.get("id")
    check("3.4.2 admit POST /students -> 201", st == 201 and qa["student_id"],
          f"{st} {res}")
    if not qa["student_id"]:
        raise RuntimeError("QA student missing - aborting")
    check("3.4.3 read-back class / section / department links",
          str(d.get("classId")) == str(qa["class_id"])
          and str(d.get("sectionId")) == str(qa["section_id"])
          and str(d.get("departmentId")) == str(qa["dept_id"]),
          f"{d.get('classId')} {d.get('sectionId')} {d.get('departmentId')}")
    check("3.4.4 guardian stored",
          d.get("guardianName") == "QA Phase6 Guardian"
          and d.get("guardianPhone") == QA_PARENT_PHONE, str(d)[:200])
    check("3.4.5 snapshot totals: total=due=2300, paid=0",
          d.get("totalAmount") == 2300.0 and d.get("dueAmount") == 2300.0
          and d.get("paidAmount") == 0.0,
          f"{d.get('totalAmount')} {d.get('dueAmount')} {d.get('paidAmount')}")
    dues = d.get("feeDues") or []
    check("3.4.6 feeDues snapshot: 5 rows, source=admission, no dueFor",
          len(dues) == 5 and all(x.get("source") == "admission" and not x.get("dueFor") for x in dues),
          str(dues))
    check("3.4.7 feeDues amounts + feeItemId linkage",
          round(sum(x["amount"] for x in dues), 2) == 2300.0
          and all(x.get("feeItemId") for x in dues), str(dues))
    check("3.4.8 feeBreakdown map matches the catalog",
          d.get("feeBreakdown") == {
              ADMISSION[0]: 1000.0, TUITION[0]: 500.0, SHARED[0]: 250.0,
              DEPT_LAB[0]: 200.0, EXAM[0]: EXAM_EDITED,
          }, str(d.get("feeBreakdown")))
    check("3.4.9 subject link stored (fee + guardian + subject admit)",
          d.get("subjects") == {QA_SUBJECT_LABEL: 0.0}, str(d.get("subjects")))

    # ---------------- 6.9 student totals ----------------
    print()
    print("== 6.9 student total / paid / due ==")
    total0 = 2300.0
    st, res = api("PUT", f"/students/{qa['student_id']}", admin,
                  body={"name": QA_STUDENT_NAME})
    d = data_of(res) or {}
    check("6.9.1 edit without totalAmount keeps the stored total",
          st == 200 and d.get("totalAmount") == total0, f"{st} {d.get('totalAmount')}")
    st, res = api("PUT", f"/students/{qa['student_id']}", admin,
                  body={"totalAmount": 2500})
    d = data_of(res) or {}
    check("6.9.2 explicit totalAmount override stored (2500)",
          st == 200 and d.get("totalAmount") == 2500.0 and d.get("dueAmount") == 2500.0,
          f"{st} {d.get('totalAmount')} {d.get('dueAmount')}")
    st, res = api("PUT", f"/students/{qa['student_id']}", admin,
                  body={"totalAmount": total0})
    d = data_of(res) or {}
    check("6.9.3 restore stored total (2300)",
          st == 200 and d.get("totalAmount") == total0 and d.get("dueAmount") == total0,
          f"{st} {d.get('totalAmount')}")

    # ---------------- 6.5 dues + cycle generate ----------------
    print()
    print("== 6.5 FeeDuesView + Generate dues ==")
    today = date.today()
    as_of = today + timedelta(days=60)
    expected_due_dates = [x.isoformat() for x in month_firsts_until(today, as_of)]
    st, res = api("POST", "/fees/catalog/generate-dues", admin, body={
        "classId": qa["class_id"], "asOf": as_of.isoformat(),
    })
    d = data_of(res) or {}
    n = d.get("created") or 0
    check("6.5.1 generate-dues (class-scoped) accrued the expected cycles",
          st == 200 and n == len(expected_due_dates) and d.get("students") == 1,
          f"{st} {d} expected={len(expected_due_dates)}")
    total1 = round(total0 + TUITION[1] * n, 2)

    st, d = student_detail(admin, qa["student_id"])
    check("6.5.2 cycles land on the student (total + due)",
          d.get("totalAmount") == total1 and d.get("dueAmount") == total1,
          f"{d.get('totalAmount')} {d.get('dueAmount')} != {total1}")
    cycle_rows = [x for x in (d.get("feeDues") or []) if x.get("source") == "cycle"]
    check("6.5.3 cycle rows: month-1st dueFor, Tuition 500 each",
          sorted(x["dueFor"] for x in cycle_rows) == sorted(expected_due_dates)
          and all(x["name"] == TUITION[0] and x["amount"] == 500.0 for x in cycle_rows),
          str(cycle_rows))

    st, res = api("POST", "/fees/catalog/generate-dues", admin, body={
        "classId": qa["class_id"], "asOf": as_of.isoformat(),
    })
    check("6.5.4 re-run is idempotent (0 created)",
          st == 200 and (data_of(res) or {}).get("created") == 0, str(res))

    st, res = api("GET", "/payments/dues", admin)
    row = next((x for x in items_of(res)
                if str(x.get("id")) == str(qa["student_id"])), None)
    check("6.5.5 dues list shows the QA student with the accrued due",
          st == 200 and row is not None and row.get("dueAmount") == total1,
          f"{st} {row}")

    # ---------------- 6.4 FeeCollectView ----------------
    print()
    print("== 6.4 FeeCollectView (collect -> receipt) ==")
    st, res = api("POST", "/payments", admin, body={
        "studentId": qa["student_id"],
        "breakdown": [
            {"feeName": ADMISSION[0], "amount": 1000, "paid": 1000,
             "feeItemId": fee_ids[ADMISSION[0]]},
            {"feeName": TUITION[0], "amount": 500, "paid": 500,
             "feeItemId": fee_ids[TUITION[0]]},
        ],
        "paymentDate": today.isoformat(),
        "paymentMethod": "cash",
        "collectorName": "QA Phase6 Runner",
        "notes": "QA Phase6 collect",
    })
    d = data_of(res) or {}
    p1 = d.get("id")
    STATE["payment_ids"].append(p1)
    check("6.4.1 multi-head collect -> 201 paid RCP- receipt",
          st == 201 and str(d.get("receiptNumber", "")).startswith("RCP-")
          and d.get("status") == "paid" and d.get("amount") == 1500.0,
          f"{st} {d}")
    check("6.4.2 breakdown attribution read-back (2 heads)",
          {x.get("feeType") for x in (d.get("breakdown") or [])}
          == {ADMISSION[0], TUITION[0]}
          and sum(x["paid"] for x in d["breakdown"]) == 1500.0,
          str(d.get("breakdown")))

    st, d2 = student_detail(admin, qa["student_id"])
    check("6.4.3 student paid/due recalculated (paid 1500)",
          d2.get("paidAmount") == 1500.0
          and d2.get("dueAmount") == round(total1 - 1500.0, 2),
          f"{d2.get('paidAmount')} {d2.get('dueAmount')}")

    st, res = api("POST", "/payments", admin, body={
        "studentId": qa["student_id"], "feeType": TUITION[0],
        "amount": 500, "discount": 0, "paid": 300,
        "paymentDate": today.isoformat(), "paymentMethod": "cash",
        "collectorName": "QA Phase6 Runner",
    })
    d3 = data_of(res) or {}
    STATE["payment_ids"].append(d3.get("id"))
    check("6.4.4 partial collect -> status partial, receipt due 200",
          st == 201 and d3.get("status") == "partial" and d3.get("due") == 200.0,
          f"{st} {d3}")
    st, d4 = student_detail(admin, qa["student_id"])
    check("6.4.5 paid accumulates across receipts (1800)",
          d4.get("paidAmount") == 1800.0
          and d4.get("dueAmount") == round(total1 - 1800.0, 2),
          f"{d4.get('paidAmount')} {d4.get('dueAmount')}")

    st, res = api("POST", "/payments", admin, body={
        "studentId": "stu_missing", "amount": 100, "paid": 100,
    })
    check("6.4.6 collect for a missing student -> 400 'Student not found'",
          st == 400 and "Student not found" in str(res), f"{st} {res}")

    # ---------------- 6.6 PaymentsView + ReceiptView ----------------
    print()
    print("== 6.6 PaymentsView + ReceiptView ==")
    st, res = api("GET", "/payments", admin, params={
        "search": QA_STUDENT_NAME, "perPage": 50,
    })
    check("6.6.1 search by student name -> 2 receipts",
          st == 200 and total_of(res) == 2, f"{st} {total_of(res)}")
    st, res = api("GET", "/payments", admin, params={
        "search": QA_STUDENT_NAME, "feeType": TUITION[0], "perPage": 50,
    })
    check("6.6.2 feeType filter -> 1 row", total_of(res) == 1, f"{total_of(res)}")
    st, res = api("GET", "/payments", admin, params={
        "search": QA_STUDENT_NAME, "status": "partial", "perPage": 50,
    })
    check("6.6.3 status=partial filter -> 1 row", total_of(res) == 1,
          f"{total_of(res)}")
    st, res = api("GET", "/payments", admin, params={
        "search": QA_STUDENT_NAME, "from": today.isoformat(),
        "to": today.isoformat(), "perPage": 50,
    })
    check("6.6.4 date range covers both receipts", total_of(res) == 2,
          f"{total_of(res)}")
    st, res = api("GET", "/payments", admin, params={
        "search": QA_STUDENT_NAME, "ordering": "-amount", "perPage": 50,
    })
    first = (items_of(res) or [{}])[0]
    check("6.6.5 ordering=-amount puts the 1500 receipt first",
          first.get("amount") == 1500.0, str(first))
    st, res = api("GET", f"/payments/{p1}", admin)
    d = data_of(res) or {}
    check("6.6.6 receipt detail: number / student / collector / notes",
          st == 200 and d.get("receiptNumber") == first.get("receiptNumber")
          and d.get("studentName") == QA_STUDENT_NAME
          and d.get("collectorName") == "QA Phase6 Runner"
          and d.get("notes") == "QA Phase6 collect", f"{st} {d}")

    # ---------------- 6.7 PaymentBulkView ----------------
    print()
    print("== 6.7 PaymentBulkView ==")
    st, res = api("POST", "/payments/bulk", admin, body={"records": [
        {"studentId": qa["student_id"], "feeType": DEPT_LAB[0], "amount": 200,
         "discount": 0, "paid": 200, "paymentDate": today.isoformat()},
        {"studentId": "stu_missing", "feeType": DEPT_LAB[0], "amount": 100,
         "discount": 0, "paid": 100, "paymentDate": today.isoformat()},
    ]})
    d = data_of(res) or {}
    created = d.get("created") or []
    errors = d.get("errors") or []
    if created:
        STATE["payment_ids"].append(created[0].get("id"))
    check("6.7.1 bulk -> 1 created + row-2 'Student not found' error",
          st == 201 and len(created) == 1 and len(errors) == 1
          and errors[0].get("row") == 2
          and "Student not found" in errors[0].get("message", ""),
          f"{st} {d}")
    check("6.7.2 bulk receipt is a paid RCP- row",
          bool(created) and str(created[0].get("receiptNumber", "")).startswith("RCP-")
          and created[0].get("status") == "paid", str(created))
    st, d2 = student_detail(admin, qa["student_id"])
    check("6.7.3 bulk money lands on the student (paid 2000, due recalc)",
          d2.get("paidAmount") == 2000.0
          and d2.get("dueAmount") == round(total1 - 2000.0, 2),
          f"{d2.get('paidAmount')} {d2.get('dueAmount')}")
    st, res = api("GET", "/payments", admin, params={
        "search": QA_STUDENT_NAME, "perPage": 50,
    })
    check("6.7.4 payments list now shows 3 receipts", total_of(res) == 3,
          f"{total_of(res)}")

    # ---------------- 6.10 ParentFeesView ----------------
    print()
    print("== 6.10 ParentFeesView (parent scope) ==")
    st, res = api("POST", "/coaching/users", admin, body={
        "username": QA_PARENT_USERNAME, "name": "QA Phase6 Guardian",
        "password": QA_PARENT_PASSWORD, "role": "parent",
        "phone": QA_PARENT_PHONE, "children": [qa["student_id"]],
    })
    d = data_of(res) or {}
    qa["parent_id"] = d.get("id")
    check("6.10.1 QA parent login created + linked to the QA child",
          st == 201 and qa["parent_id"], f"{st} {res}")
    parent = login(QA_PARENT_USERNAME, QA_PARENT_PASSWORD)
    STATE["parent"] = parent

    st, res = api("GET", "/students", parent, params={"perPage": 500})
    kids = items_of(res)
    check("6.10.2 parent /students scope = exactly the QA child",
          st == 200 and len(kids) == 1
          and str(kids[0].get("id")) == str(qa["student_id"]), f"{st} {kids}")
    st, res = api("GET", "/payments", parent, params={
        "studentId": qa["student_id"], "perPage": 500,
    })
    prow = items_of(res)
    check("6.10.3 parent fee history = the 3 own receipts",
          st == 200 and len(prow) == 3
          and all(str(x.get("studentId")) == str(qa["student_id"]) for x in prow),
          f"{st} {prow}")
    st, d = student_detail(parent, qa["student_id"])
    check("6.10.4 parent child detail shows due + feeBreakdown",
          st == 200 and d.get("dueAmount") == round(total1 - 2000.0, 2)
          and len(d.get("feeBreakdown") or {}) == 5, f"{st} {str(d)[:200]}")
    real_id = STATE["baseline"].get("real_student")
    if real_id:
        st, res = api("GET", f"/students/{real_id}", parent)
        check("6.10.5 foreign child -> 404 for the parent", st == 404, f"{st}")


def cleanup():
    admin = STATE["admin"]
    qa = STATE["qa"]
    print()
    print("== cleanup ==")

    # 1) QA payments first (delete reverses the ledger post + recalc).
    ids = [i for i in STATE.get("payment_ids", []) if i]
    if qa.get("student_id"):
        try:
            st, res = api("GET", "/payments", admin, params={
                "search": QA_STUDENT_NAME, "perPage": 500,
            })
            for row in items_of(res):
                if row.get("id") and row.get("id") not in ids:
                    ids.append(row.get("id"))
        except Exception as exc:
            note(f"payment scan failed: {exc!r}")
    for pid in ids:
        try:
            st, _ = api("DELETE", f"/payments/{pid}", admin)
            print(f"  delete payment {pid}: {st}")
        except Exception as exc:
            note(f"payment delete {pid} failed: {exc!r}")

    # 2) QA parent login.
    if qa.get("parent_id"):
        try:
            st, _ = api("DELETE", f"/coaching/users/{qa['parent_id']}", admin)
            print(f"  delete parent login {QA_PARENT_USERNAME}: {st}")
        except Exception as exc:
            note(f"parent user delete failed: {exc!r}")
    try:
        st, res = api("GET", "/coaching/users", admin)
        for u in items_of(res):
            if str(u.get("username", "")).startswith("qa_phase6"):
                st, _ = api("DELETE", f"/coaching/users/{u.get('id')}", admin)
                print(f"  cleanup user {u.get('username')}: {st}")
    except Exception as exc:
        note(f"user scan failed: {exc!r}")

    # 3) QA student (cascades guardian + fee snapshot + subject links).
    if qa.get("student_id"):
        try:
            st, _ = api("DELETE", f"/students/{qa['student_id']}", admin)
            print(f"  delete student {qa['student_id']}: {st}")
        except Exception as exc:
            note(f"student delete failed: {exc!r}")

    # 4) QA subject (explicit remove before the class goes).
    try:
        st, res = api("GET", "/meta/subjects", admin,
                      params={"classId": qa.get("class_id")})
        for s in items_of(res):
            if str(s.get("label")) == QA_SUBJECT_LABEL:
                st, _ = api("DELETE", f"/meta/subjects/{s.get('id')}", admin)
                print(f"  delete subject {QA_SUBJECT_LABEL}: {st}")
    except Exception as exc:
        note(f"subject scan failed: {exc!r}")

    # 5) QA fee items in both scopes (unused now -> hard delete).
    fee_ids = set()
    for dept in (None, qa.get("dept_id")):
        try:
            st, rows = scope_rows(admin, qa.get("class_id"), dept)
            for r in rows:
                if r.get("id"):
                    fee_ids.add(r["id"])
        except Exception as exc:
            note(f"catalog scan failed: {exc!r}")
    for fid in sorted(fee_ids):
        try:
            st, res = api("DELETE", "/fees/catalog", admin, params={"id": fid})
            print(f"  delete fee {fid}: {st}")
        except Exception as exc:
            note(f"fee delete {fid} failed: {exc!r}")

    # 6) QA class (section + department cascade).
    if qa.get("class_id"):
        try:
            st, _ = api("DELETE", f"/meta/classes/{qa['class_id']}", admin)
            print(f"  delete class {qa['class_id']}: {st}")
        except Exception as exc:
            note(f"class delete failed: {exc!r}")


def restore_checks():
    admin = STATE["admin"]
    base = STATE["baseline"]
    if not admin or not base:
        return
    print()
    print("== restore ==")
    try:
        st, res = api("GET", "/meta/classes", admin)
        classes = sorted((r.get("id"), r.get("label")) for r in items_of(res))
        check("restore: class ladder back to baseline",
              classes == base["classes"], f"{len(classes)} classes")
        st, res = api("GET", "/students", admin, params={"perPage": 1})
        check("restore: student total back to baseline",
              total_of(res) == base["students_total"],
              f"{total_of(res)} != {base['students_total']}")
        st, res = api("GET", "/fees/catalog/overview", admin)
        check("restore: fee catalog overview back to baseline",
              len(items_of(res)) == base["catalog"],
              f"{len(items_of(res))} != {base['catalog']}")
        st, res = api("GET", "/payments", admin, params={"perPage": 1})
        check("restore: payment rows back to baseline",
              total_of(res) == base["payments"],
              f"{total_of(res)} != {base['payments']}")
        st, res = api("GET", "/ledger", admin)
        check("restore: ledger rows back to baseline (IN posts reversed)",
              len(items_of(res)) == base["ledger"],
              f"{len(items_of(res))} != {base['ledger']}")
        st, res = api("GET", "/payments/dues", admin)
        check("restore: dues list back to baseline",
              len(items_of(res)) == base["dues"],
              f"{len(items_of(res))} != {base['dues']}")
        st, res = api("GET", "/payment-methods", admin)
        methods = sorted(str(m.get("id")) for m in items_of(res))
        check("restore: payment methods unchanged",
              methods == base["methods"], f"{methods} != {base['methods']}")
        st, res = api("GET", "/coaching/users", admin)
        users = {str(u.get("username")) for u in items_of(res)}
        check("restore: no qa_phase6 users left",
              not any(u.startswith("qa_phase6") for u in users),
              str(sorted(u for u in users if u.startswith("qa_"))))
    except Exception as exc:
        note(f"restore checks failed: {exc!r}")


def main():
    print("== setup: logins + baseline ==")
    admin = login("admin", "admin123")
    STATE["admin"] = admin
    snapshot(admin)
    base = STATE["baseline"]
    print(f"baseline: classes={len(base['classes'])} students={base['students_total']} "
          f"catalog={base['catalog']} payments={base['payments']} "
          f"ledger={base['ledger']} dues={base['dues']}")
    print(f"real student for the 404 probe: {base['real_student']}")

    try:
        run(admin)
    finally:
        cleanup()
        restore_checks()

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
