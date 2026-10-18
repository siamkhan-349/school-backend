"""Module entitlement verifier — what the super-admin Modules page really gates.

Toggles the active subscription's ``enabled_modules`` through the real API as
the super admin, probes representative endpoints per module while locked, and
restores the original list in a ``finally`` block. No QA rows are created; the
only mutation is the temporary entitlement flip, which the script verifies it
has undone before exiting.

Findings pinned by this script:
  * the base set is the single ``core`` key (platform shell + students +
    academic setup + free SMS): it cannot be switched off — every non-empty
    write re-adds it and a raw attempt to drop it is ignored; an empty list
    is the suspended / total-lockout state;
  * each add-on (attendance, routine, exam_result, payment, payroll, notice,
    parent, staff, accounts, users) is enforced at the API while locked —
    gated endpoints answer 403 "This feature is not enabled for your
    institute.", the admin token is refused and the super admin bypasses;
  * the login panels (teacher, parent, accountant) refuse new accounts of
    their role while locked — the shell block itself is the Vue router;
  * dependencies close on resolution: attendance/routine/exam_result/payroll/
    notice/users pull ``staff``, and ``monitor`` pulls attendance (and staff);
  * the read-open paths (/system/config, /salary-types, /filter-options) keep
    answering reads while locked and gate only their writes;
  * base endpoints (/students) stay open while an add-on is locked;
  * writes are super-admin only (admin/parent/teacher 403); reads are open to
    any signed-in user (the shell fetches entitlements on load).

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
BASE_MODULES = {"core"}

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
        canonical = set_modules(super_t, sorted(original))  # normalise (adds core if any)
        check("A1b base key present in canonical", BASE_MODULES <= canonical, str(canonical))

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

        # the base key rides with every non-empty list and cannot be dropped
        base_only = set_modules(super_t, ["core"])
        check("C1 core only write accepted", base_only == {"core"}, str(base_only))
        attempt = set_modules(super_t, sorted(canonical - {"core"}))
        check("C2 core cannot be dropped (auto re-added)", attempt == canonical, str(attempt))
        addon = set_modules(super_t, ["notice"])
        check(
            "C3 add-on write pulls core + dependencies",
            addon == {"core", "notice", "staff"},
            str(addon),
        )
        set_modules(super_t, sorted(canonical))
        check("C4 restored after base probes", set(modules_of(super_t)["enabledModules"]) == canonical)

        # capture a seeded parent login while the parent module is on
        status, res = api("GET", "/coaching/users", token=admin_t, params={"role": "parent"})
        parent_items = items_of(res)
        parent_id = parent_items[0]["id"] if parent_items else None
        check("P0 seeded parent login listed while parent module on", bool(parent_id), f"{status} {res}")

        reps = {
            "attendance": (["/attendance", "/staff-attendance"], ["monitor"]),
            "routine": (["/routines"], []),
            "exam_result": (["/results", "/teacher-exams"], []),
            "payment": (["/payments", "/payment-methods", "/fees/heads"], []),
            "payroll": (["/salary", "/leaves"], []),
            "notice": (["/events"], []),
            "parent": (["/parent/results"], []),
            "staff": (
                ["/teachers", "/staff", "/employees", "/teacher-subjects"],
                ["attendance", "routine", "exam_result", "payroll", "notice", "users", "monitor"],
            ),
            "accounts": (["/ledger", "/ledger/summary", "/ledger-heads"], []),
            "users": (["/coaching/users"], []),
        }
        controls = ["/school/modules", "/meta/classes", "/reports/overview", "/students"]

        for module, (paths, also_off) in reps.items():
            target = canonical - {module} - set(also_off)
            locked = set_modules(super_t, sorted(target))
            check(f"D[{module}] removed from list", module not in locked, str(locked))

            for p in paths:
                status, res = api("GET", p, token=admin_t)
                check(
                    f"D[{module}] {p} -> 403 gate message",
                    status == 403 and GATE_MESSAGE in msg_of(res),
                    f"{status} {msg_of(res)}",
                )
            for c in controls:
                status, res = api("GET", c, token=admin_t)
                check(f"D[{module}] control {c} open", status == 200, f"{status} {res}")
            if module == "attendance":
                status, res = api("GET", "/attendance", token=super_t)
                check("D[attendance] superadmin bypasses the gate", status == 200, f"{status} {res}")
            if module == "staff":
                # The teacher's own profile stays readable while the records
                # screen is locked (404 just means this login is unlinked).
                status, res = api("GET", "/teachers/me", token=teacher_t)
                check(
                    "D[staff] /teachers/me stays open for the teacher",
                    status in (200, 404),
                    f"{status} {msg_of(res)}",
                )
                status, res = api("POST", "/teachers", token=admin_t, body={"name": "QA Probe"})
                check(
                    "D[staff] teacher create refused",
                    status == 403 and GATE_MESSAGE in msg_of(res),
                    f"{status} {msg_of(res)}",
                )
            if module == "payroll":
                # Read-open, write-gated: the teacher form's salary-type
                # picker keeps reading while the module is locked.
                status, res = api("GET", "/salary-types", token=admin_t)
                check("D[payroll] /salary-types read stays open", status == 200, f"{status} {res}")
                status, res = api("POST", "/salary-types", token=admin_t, body={"name": "QA Probe Type"})
                check(
                    "D[payroll] /salary-types write refused",
                    status == 403 and GATE_MESSAGE in msg_of(res),
                    f"{status} {msg_of(res)}",
                )
            if module == "users":
                # The entitlements read must not be swallowed by the users
                # prefix: /coaching/modules belongs to no module.
                status, res = api("GET", "/coaching/modules", token=admin_t)
                check("D[users] /coaching/modules stays open", status == 200, f"{status} {res}")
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

        # Login panels: a locked panel refuses new accounts of its role — the
        # login would have no shell to sign into. The shell block itself is
        # the Vue router; this pins the server side.
        for panel in ("teacher", "parent", "accountant"):
            locked = set_modules(super_t, sorted(canonical - {panel}))
            check(f"M[{panel}] removed from list", panel not in locked, str(locked))
            status, res = api(
                "POST", "/coaching/users", token=admin_t,
                body={
                    "username": f"qa_panel_{panel}",
                    "name": "QA Panel Probe",
                    "password": "probepass123",
                    "role": panel,
                },
            )
            check(
                f"M[{panel}] create into locked panel refused",
                status == 403 and "locked" in msg_of(res).lower(),
                f"{status} {msg_of(res)}",
            )
            status, res = api(
                "GET", "/coaching/users", token=admin_t,
                params={"search": f"qa_panel_{panel}"},
            )
            check(
                f"M[{panel}] no account was written",
                status == 200 and items_of(res) == [],
                f"{status} {res}",
            )
            set_modules(super_t, sorted(canonical))
            check(
                f"M[{panel}] restored",
                set(modules_of(super_t)["enabledModules"]) == canonical,
            )
        print(
            "NOTE monitor: display-screen logins are not created through "
            "/coaching/users, so its panel gate is the Vue router; the module's "
            "server side is the Attendance dependency (see K[monitor])."
        )

        # Dependency closure: a dependent module cannot resolve without its
        # data module — adding one key pulls the rest along.
        closure_cases = {
            "routine": (["core", "routine"], {"core", "routine", "staff"}),
            "users": (["core", "users"], {"core", "users", "staff"}),
            "attendance": (["core", "attendance"], {"core", "attendance", "staff"}),
            "monitor": (
                ["core", "monitor"],
                {"core", "monitor", "attendance", "staff"},
            ),
            "staff": (["core", "staff"], {"core", "staff"}),
        }
        for label, (requested, expected) in closure_cases.items():
            resolved = set_modules(super_t, requested)
            check(f"K[{label}] closure {sorted(expected)}", resolved == expected, str(resolved))
        attempt = set_modules(super_t, sorted(canonical - {"staff"}))
        check("K[staff] pulled back while dependents are on", attempt == canonical, str(attempt))
        set_modules(super_t, sorted(canonical))

        # Settings: reads stay open while the module is locked — the shell
        # shows the school name on every screen and the forms read the
        # timings — and the writes are the lock. Filter option reads stay
        # open too, with their write check living in the view so the fee-only
        # rows stay writable for the fee setup.
        locked = set_modules(super_t, sorted(canonical - {"settings"}))
        check("S1 settings removed from list", "settings" not in locked, str(locked))
        status, res = api("GET", "/system/config", token=admin_t)
        school_name = ((res or {}).get("data") or {}).get("schoolName") if status == 200 else None
        check("S2 config read stays open while locked", status == 200, f"{status} {res}")
        status, res = api(
            "PATCH", "/system/config", token=admin_t,
            body={"schoolName": "QA Probe School"},
        )
        check(
            "S3 config write refused while locked",
            status == 403 and GATE_MESSAGE in msg_of(res),
            f"{status} {msg_of(res)}",
        )
        status, res = api("GET", "/system/config", token=super_t)
        check("S4 superadmin still reads config", status == 200, f"{status} {res}")
        status, res = api("GET", "/filter-options", token=admin_t)
        check("S5 filter-options read stays open", status == 200, f"{status} {res}")
        status, res = api(
            "POST", "/filter-options", token=admin_t,
            body={"category": "other", "label": "qa_probe_option"},
        )
        check(
            "S6 filter-options write refused while locked",
            status == 403 and "platform team" in msg_of(res).lower(),
            f"{status} {msg_of(res)}",
        )
        status, res = api("GET", "/filter-options", token=admin_t)
        labels = [str((i or {}).get("label", "")) for i in items_of(res)]
        check("S7 no filter option was written", "qa_probe_option" not in labels, str(labels[-3:]))
        back = set_modules(super_t, sorted(canonical))
        check("S8 settings restored", back == canonical, str(back))
        if school_name:
            status, res = api(
                "PATCH", "/system/config", token=admin_t,
                body={"schoolName": school_name},
            )
            check(
                "S10 config write accepted again after restore (same value)",
                status == 200,
                f"{status} {res}",
            )
        status, res = api("GET", "/system/config", token=admin_t)
        now_name = ((res or {}).get("data") or {}).get("schoolName")
        check(
            "S9 school name untouched by the refused write",
            now_name != "QA Probe School",
            repr(now_name),
        )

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
            "E4 base endpoint 403 while suspended",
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
        print(
            "NOTE suspended: the Vue router sends non-superadmin sessions to "
            "/suspended; Core is locked in the Modules UI so [] is reachable "
            "only through the API (code-read)."
        )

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
