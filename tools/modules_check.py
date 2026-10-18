"""Module entitlement verifier — what the super-admin Modules page really gates.

Toggles the active subscription's ``enabled_modules`` through the real API as
the super admin, probes representative endpoints per module while locked, and
restores the original (dependency-closed) list in a ``finally`` block. No QA
rows are created; the only mutation is the temporary entitlement flip, which
the script verifies it has undone before exiting.

Findings pinned by this script:
  * every toggleable module except ``academics`` is enforced at the API while
    locked — gated endpoints answer 403 "This feature is not enabled for your
    institute.", the admin token is refused and the super admin bypasses;
  * ``academics`` locks the UI only — /meta/* master data stays reachable
    because students/attendance/routine pages read it too;
  * ``payroll`` implies ``students`` (dependency resolve on write);
  * writes are super-admin only (admin/parent/teacher 403); reads are open to
    any signed-in user (the shell fetches entitlements on load);
  * an empty list means suspended: gated endpoints 403 while platform
    endpoints and the super admin stay reachable.

Usage:
    python manage.py runserver            # shell 1 (port 8000)
    python tools/modules_check.py         # shell 2, from school_backend/
"""

import json
import time
from urllib import request as urlrequest
from urllib.error import HTTPError
from urllib.parse import urlencode

BASE = "http://127.0.0.1:8000"
GATE_MESSAGE = "This feature is not enabled for your institute."

PASS = 0
FAIL = 0


def check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"PASS {label}")
    else:
        FAIL += 1
        print(f"FAIL {label} :: {detail}")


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


def modules_of(token):
    status, res = api("GET", "/coaching/modules", token=token)
    assert status == 200, f"GET /coaching/modules failed: {status} {res}"
    return res["data"]


def set_modules(token, keys):
    status, res = api("PUT", "/coaching/modules", token=token, body={"enabledModules": list(keys)})
    assert status == 200, f"PUT /coaching/modules failed: {status} {res}"
    return set(res["data"]["enabledModules"])


def msg_of(res):
    return str((res or {}).get("message") or "")


def items_of(res):
    data = (res or {}).get("data")
    if isinstance(data, dict):
        return data.get("items") or []
    if isinstance(data, list):
        return data
    return []


def main():
    super_t = login("superadmin", "super123")
    admin_t = login("admin", "admin123")
    parent_t = login("parent", "parent123")
    teacher_t = login("teacher", "teacher123")

    baseline = modules_of(super_t)
    original = set(baseline["enabledModules"])
    check(
        "A1 baseline list non-empty (not suspended)",
        len(original) > 0 and baseline["suspended"] is False,
        str(baseline),
    )
    canonical = original
    try:
        canonical = set_modules(super_t, sorted(original))  # normalise: adds deps if any
        check("A1b write works + dependency-closed", canonical >= original, str(canonical))

        # reads are open to any signed-in role (the shell fetches this on load)
        check("A2 admin reads entitlements", api("GET", "/coaching/modules", token=admin_t)[0] == 200)
        status, res = api("GET", "/coaching/modules", token=parent_t)
        check("A3 parent reads entitlements", status == 200, f"{status} {res}")
        status, res = api("GET", "/school/modules", token=admin_t)
        mods = set(((res or {}).get("data") or {}).get("modules") or [])
        check(
            "A4 /school/modules mirrors the subscription",
            status == 200 and mods == canonical,
            f"{status} {mods}",
        )

        # writes are super-admin only
        status, res = api(
            "PUT", "/coaching/modules", token=admin_t,
            body={"enabledModules": sorted(canonical)},
        )
        check("B1 admin write refused 403", status == 403, f"{status} {res}")
        status, res = api(
            "PUT", "/coaching/modules", token=parent_t, body={"enabledModules": ["core"]}
        )
        check("B2 parent write refused 403", status == 403, f"{status} {res}")
        status, res = api(
            "PUT", "/coaching/modules", token=teacher_t, body={"enabledModules": ["core"]}
        )
        check("B3 teacher write refused 403", status == 403, f"{status} {res}")

        # dependency: payroll implies students
        dep = set_modules(super_t, ["core", "payroll"])
        check("C1 payroll pulls students in", dep == {"core", "payroll", "students"}, str(dep))
        set_modules(super_t, sorted(canonical))
        check("C2 restored after dependency probe", set(modules_of(super_t)["enabledModules"]) == canonical)

        # capture a seeded parent login while the parent module is on
        status, res = api("GET", "/coaching/users", token=admin_t, params={"role": "parent"})
        parent_items = items_of(res)
        parent_id = parent_items[0]["id"] if parent_items else None
        check("P0 seeded parent login listed while parent module on", bool(parent_id), f"{status} {res}")

        reps = {
            "students": ["/students"],
            "attendance": ["/attendance", "/staff-attendance"],
            "routine": ["/routines"],
            "exam_result": ["/results"],
            "payment": ["/payments", "/payment-methods", "/fees/heads"],
            "payroll": ["/salary", "/leaves"],
            "sms": ["/sms/messages", "/sms/balance"],
            "notice": ["/events"],
            "parent": ["/parent/results"],
            "academics": ["/meta/classes"],
        }
        controls = ["/school/modules", "/meta/classes", "/reports/overview"]

        for module, paths in reps.items():
            target = canonical - {module}
            if module == "students":
                target -= {"payroll"}  # dependency: payroll would pull students back
            locked = set_modules(super_t, sorted(target))
            check(f"D[{module}] removed from list", module not in locked, str(locked))

            for p in paths:
                status, res = api("GET", p, token=admin_t)
                if module == "academics":
                    check(
                        f"D[academics] {p} stays open (UI-only lock)",
                        status != 403,
                        f"{status} {res}",
                    )
                else:
                    check(
                        f"D[{module}] {p} -> 403 gate message",
                        status == 403 and GATE_MESSAGE in msg_of(res),
                        f"{status} {msg_of(res)}",
                    )
            for c in controls:
                status, res = api("GET", c, token=admin_t)
                check(f"D[{module}] control {c} open", status == 200, f"{status} {res}")
            if module == "students":
                status, res = api("GET", "/students", token=super_t)
                check("D[students] superadmin bypasses the gate", status == 200, f"{status} {res}")
            if module == "parent" and parent_id:
                status, res = api("GET", "/coaching/users", token=admin_t, params={"role": "parent"})
                check(
                    "D[parent] parents hidden from Users list",
                    status == 200 and items_of(res) == [],
                    f"{status} {res}",
                )
                status, res = api("GET", f"/coaching/users/{parent_id}", token=admin_t)
                check("D[parent] parent login retrieve -> 404", status == 404, f"{status} {res}")

            back = set_modules(super_t, sorted(canonical))
            check(f"D[{module}] restored", back == canonical, str(back))
            for p in paths:
                status, res = api("GET", p, token=admin_t)
                check(f"D[{module}] {p} open again", status != 403, f"{status} {res}")
            if module == "parent" and parent_id:
                status, res = api("GET", f"/coaching/users/{parent_id}", token=admin_t)
                check("D[parent] parent login visible again", status == 200, f"{status} {res}")

        # suspended: an existing subscription with an empty list turns everything off
        empty = set_modules(super_t, [])
        check("E1 empty list accepted", empty == set(), str(empty))
        data = modules_of(super_t)
        check(
            "E2 suspended true",
            data["suspended"] is True and data["enabledModules"] == [],
            str(data),
        )
        status, res = api("GET", "/school/modules", token=admin_t)
        mods = ((res or {}).get("data") or {}).get("modules")
        check("E3 /school/modules -> []", status == 200 and mods == [], f"{status} {mods}")
        status, res = api("GET", "/students", token=admin_t)
        check(
            "E4 admin gated endpoint 403 while suspended",
            status == 403 and GATE_MESSAGE in msg_of(res),
            f"{status} {msg_of(res)}",
        )
        status, res = api("GET", "/students", token=super_t)
        check("E5 superadmin still reachable", status == 200, f"{status} {res}")
        status, res = api("GET", "/meta/classes", token=admin_t)
        check("E6 platform data stays reachable", status == 200, f"{status} {res}")
        status, res = api("GET", "/coaching/modules", token=parent_t)
        check(
            "E7 parent read reports suspended",
            status == 200 and ((res or {}).get("data") or {}).get("suspended") is True,
            f"{status} {res}",
        )
        print("NOTE suspended: the Vue router sends non-superadmin sessions to /suspended (code-read, H16a).")

        set_modules(super_t, sorted(canonical))
        final = modules_of(super_t)
        check(
            "G1 final restore exact + not suspended",
            set(final["enabledModules"]) == canonical and final["suspended"] is False,
            str(final),
        )
    finally:
        # Best-effort restore if the run died mid-toggle.
        try:
            current = modules_of(super_t)
            if set(current["enabledModules"]) != canonical or current["suspended"]:
                set_modules(super_t, sorted(canonical))
            check(
                "RESTORE verify",
                set(modules_of(super_t)["enabledModules"]) == canonical,
            )
        except Exception as exc:  # pragma: no cover - only on a dead server
            print(f"WARNING restore failed: {exc}")

    print(f"\nmodules_check: {PASS} PASS, {FAIL} FAIL")


if __name__ == "__main__":
    main()
