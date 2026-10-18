"""Phase 1 verification — row 1.13: class lifecycle E2E.

Real-server flow check for `ClassCreateView → ClassDetailView → delete`:
create (sections + departments + hours) → read-back → bad-hours refused →
duplicate refused → edit (rename + order + hours) → read-back → bad-hours
edit refused without touching the stored hours → section add/remove →
delete → ladder back to baseline.

QA rows are named "QA Class 13 ..." and are removed in a `finally` block no
matter where the run stops.

Usage:
    python manage.py runserver            # shell 1 (port 8000)
    python tools/phase1_check.py          # shell 2, from school_backend/
"""

import json
import time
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


def login(username, password):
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
        break
    assert status == 200 and isinstance(res, dict) and res.get("access"), (
        f"login {username} failed: {status} {res}"
    )
    return res["access"]


def data_of(res):
    return (res or {}).get("data")


def classes_of(admin):
    st, res = api("GET", "/meta/classes", admin)
    assert st == 200 and isinstance(data_of(res), list), f"/meta/classes {st} {res}"
    return data_of(res)


QA_LABEL_BASE = "QA Class 13"
QA_SECTION_A = "QA-A"
QA_SECTION_B = "QA-B"
QA_DEPT = "QA-D"


def cleanup(admin):
    """Remove any QA Class 13 leftovers — class delete cascades its sections."""
    for row in classes_of(admin):
        if str(row.get("label", "")).startswith(QA_LABEL_BASE):
            st, _ = api("DELETE", f"/meta/classes/{row.get('id')}", admin)
            print(f"  cleanup leftover class {row.get('label')}: {st}")


def main():
    admin = login("admin", "admin123")
    print("login ok (admin)")

    baseline = classes_of(admin)
    base_count = len(baseline)
    base_ids = {c.get("id") for c in baseline}
    base_label = next(
        (c.get("label") for c in baseline if not str(c.get("label", "")).startswith(QA_LABEL_BASE)),
        "Class 1",
    )
    print(f"baseline classes: {base_count}")

    qa_id = None
    try:
        # ---- 1.13.1 create: sections + departments + hours ----
        st, res = api("POST", "/meta/classes", admin, body={
            "label": QA_LABEL_BASE,
            "sections": [QA_SECTION_A],
            "departments": [QA_DEPT],
            "startTime": "08:00",
            "endTime": "12:00",
        })
        created = data_of(res) or {}
        qa_id = created.get("id")
        check("1.13.1 create class (sections+departments+hours) -> 201",
              st == 201 and qa_id,
              f"{st} {res}")
        check("1.13.2 created echo: label/hours/hasDepartments",
              created.get("label") == QA_LABEL_BASE
              and created.get("startTime") == "08:00"
              and created.get("endTime") == "12:00"
              and created.get("hasDepartments") is True
              and created.get("sessionId") == "",
              str(created))

        # ---- 1.13.3 read-back: ladder + sections + departments ----
        rows = classes_of(admin)
        row = next((r for r in rows if r.get("id") == qa_id), None)
        check("1.13.3 created class is on the ladder",
              row is not None and len(rows) == base_count + 1,
              f"count={len(rows)} want {base_count + 1}")
        st, res = api("GET", "/meta/sections", admin, params={"classId": qa_id})
        sec_labels = [s.get("label") for s in (data_of(res) or [])]
        check("1.13.4 section QA-A created with the class",
              st == 200 and QA_SECTION_A in sec_labels, f"{st} {sec_labels}")
        st, res = api("GET", "/meta/departments", admin, params={"classId": qa_id})
        dept_labels = [d.get("label") for d in (data_of(res) or [])]
        check("1.13.5 department QA-D created with the class",
              st == 200 and QA_DEPT in dept_labels, f"{st} {dept_labels}")

        # ---- 1.13.6 bad hours refused at create ----
        st, res = api("POST", "/meta/classes", admin, body={
            "label": f"{QA_LABEL_BASE} Bad",
            "startTime": "12:00",
            "endTime": "08:00",
        })
        check("1.13.6 create end<=start -> 400 (message says why)",
              st == 400 and "after start" in str((res or {}).get("message")),
              f"{st} {res}")
        labels = [c.get("label") for c in classes_of(admin)]
        check("1.13.7 bad-hours class was NOT created",
              f"{QA_LABEL_BASE} Bad" not in labels, str(labels))

        # ---- 1.13.8 duplicate refused ----
        st, res = api("POST", "/meta/classes", admin, body={"label": QA_LABEL_BASE})
        check("1.13.8 duplicate label -> 400", st == 400, f"{st} {res}")

        # ---- 1.13.9 edit: rename + order + hours ----
        st, res = api("PUT", f"/meta/classes/{qa_id}", admin, body={
            "label": f"{QA_LABEL_BASE}B",
            "sortOrder": 999,
            "startTime": "08:30",
            "endTime": "11:30",
        })
        edited = data_of(res) or {}
        check("1.13.9 edit rename+order+hours -> 200",
              st == 200 and edited.get("label") == f"{QA_LABEL_BASE}B"
              and edited.get("sortOrder") == 999
              and edited.get("startTime") == "08:30"
              and edited.get("endTime") == "11:30",
              f"{st} {edited}")

        # ---- 1.13.10 bad-hours edit refused, stored hours untouched ----
        st, res = api("PUT", f"/meta/classes/{qa_id}", admin, body={"endTime": "07:00"})
        check("1.13.10 edit end<=start -> 400", st == 400, f"{st} {res}")
        rows = classes_of(admin)
        row = next((r for r in rows if r.get("id") == qa_id), None)
        check("1.13.11 stored hours unchanged after refused edit",
              row is not None and row.get("endTime") == "11:30",
              str(row))

        # ---- 1.13.12 rename onto an existing label refused ----
        st, res = api("PUT", f"/meta/classes/{qa_id}", admin, body={"label": base_label})
        check("1.13.12 rename to existing label -> 400", st == 400, f"{st} {res}")

        # ---- 1.13.13 section add/remove inside the class ----
        st, res = api("POST", "/meta/sections", admin, body={
            "classId": qa_id, "label": QA_SECTION_B,
        })
        sec_id = (data_of(res) or {}).get("id")
        check("1.13.13 add section QA-B -> 201", st == 201 and sec_id, f"{st} {res}")
        st, res = api("GET", "/meta/sections", admin, params={"classId": qa_id})
        sec_labels = [s.get("label") for s in (data_of(res) or [])]
        check("1.13.14 read-back has both sections",
              sorted(sec_labels) == sorted([QA_SECTION_A, QA_SECTION_B]),
              str(sec_labels))
        st, res = api("DELETE", f"/meta/sections/{sec_id}", admin)
        check("1.13.15 remove section QA-B -> 200", st == 200, f"{st} {res}")

        # ---- 1.13.16 delete the class ----
        st, res = api("DELETE", f"/meta/classes/{qa_id}", admin)
        check("1.13.16 delete class -> 200", st == 200, f"{st} {res}")
        qa_id = None
        rows = classes_of(admin)
        check("1.13.17 class gone from the ladder",
              not any(r.get("label", "").startswith(QA_LABEL_BASE) for r in rows),
              str([r.get("label") for r in rows]))
        check("1.13.18 ladder count back to baseline",
              len(rows) == base_count and {c.get("id") for c in rows} == base_ids,
              f"count={len(rows)} want {base_count}")
    finally:
        cleanup(admin)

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
