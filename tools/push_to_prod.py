"""Push the local school database into the production API.

Reads the local Postgres through the Django ORM and replays every row against
https://schoolback1.shuvecchagroup.com over HTTP (no direct DB access on the
production side).

    python tools/push_to_prod.py                     # every stage, in order
    python tools/push_to_prod.py --stage meta        # one stage
    python tools/push_to_prod.py --from teachers     # from a stage onwards
    python tools/push_to_prod.py --dry-run --stage fees

Progress and the local-id -> prod-id map live in tools/_prod_map.json, so a
re-run skips what is already there and reuses the ids the API handed out.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

MAP_PATH = os.path.join(HERE, "_prod_map.json")


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def iso(value):
    if not value:
        return ""
    if isinstance(value, datetime.datetime):
        return value.date().isoformat()
    return value.isoformat()[:10]


def hhmm(value):
    return value.strftime("%H:%M") if value else None


def flt(value):
    return float(value or 0)


class ApiError(RuntimeError):
    def __init__(self, method, path, status, payload):
        self.method = method
        self.path = path
        self.status = status
        self.payload = payload
        detail = payload
        if isinstance(payload, dict):
            detail = payload.get("message") or payload.get("detail") or payload
        super().__init__(f"{method} {path} -> HTTP {status}: {detail}")


class Api:
    def __init__(self, base, username, password, dry=False):
        self.base = base.rstrip("/")
        self.username = username
        self.password = password
        self.dry = dry
        self.token = None
        self.requests = 0
        self.writes = 0

    def _send(self, method, path, payload, auth=True):
        url = self.base + path
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if auth and self.token:
            headers["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        last = None
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=180) as resp:
                    raw = resp.read().decode("utf-8")
                    self.requests += 1
                    return resp.status, (json.loads(raw) if raw else {})
            except urllib.error.HTTPError as exc:
                raw = exc.read().decode("utf-8", "replace")
                try:
                    parsed = json.loads(raw) if raw else {}
                except ValueError:
                    parsed = {"raw": raw[:500]}
                if exc.code in (429, 500, 502, 503, 504) and attempt < 3:
                    time.sleep(2 * (attempt + 1))
                    last = (exc.code, parsed)
                    continue
                self.requests += 1
                return exc.code, parsed
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt < 3:
                    time.sleep(2 * (attempt + 1))
                    last = (0, {"error": str(exc)})
                    continue
                raise ApiError(method, path, 0, {"error": str(exc)}) from exc
        return last

    def login(self):
        status, body = self._send(
            "POST",
            "/api/auth/login/",
            {"username": self.username, "password": self.password},
            auth=False,
        )
        if status != 200 or not body.get("access"):
            raise ApiError("POST", "/api/auth/login/", status, body)
        self.token = body["access"]
        return body.get("user") or {}

    def call(self, method, path, payload=None):
        if self.dry and method != "GET":
            print(f"    [dry] {method} {path}")
            return None
        status, body = self._send(method, path, payload)
        if status == 401:
            self.login()
            status, body = self._send(method, path, payload)
        if status >= 400 or body.get("success") is False:
            raise ApiError(method, path, status, body)
        if method != "GET":
            self.writes += 1
        return body.get("data")


def get_all(api, path, **params):
    out = []
    seen = set()
    page = 1
    while True:
        query = dict(params)
        query["page"] = page
        query["perPage"] = 500
        data = api.call("GET", path + "?" + urllib.parse.urlencode(query))
        if isinstance(data, dict) and "items" in data:
            items = data["items"]
            for item in items:
                # rows shift between pages while data is being written; skip
                # anything we already collected instead of double counting it
                key = item.get("id") if isinstance(item, dict) else None
                if key is not None:
                    if key in seen:
                        continue
                    seen.add(key)
                out.append(item)
            pagination = data.get("pagination") or {}
            per = int(pagination.get("perPage") or 20)
            total = int(pagination.get("total") or 0)
            if not items or page * per >= total:
                break
            page += 1
        elif isinstance(data, list):
            out.extend(data)
            break
        else:
            break
    return out


def get_payments(api):
    """Every receipt, enumerated one day at a time.

    The flat /payments list is ordered by payment_date only, so paging over it
    can hand back the same row twice and skip others when a busy day falls on a
    page boundary. Filtering to a single day keeps each response under one page.
    """
    from finance.models import Payment

    days = sorted({iso(d) for d in Payment.objects.values_list("payment_date", flat=True)})
    out = []
    seen = set()
    for day in days:
        data = api.call("GET", f"/payments?from={day}&to={day}&page=1&perPage=500")
        items = data["items"] if isinstance(data, dict) and "items" in data else data
        for row in items:
            key = row.get("id")
            if key in seen:
                continue
            seen.add(key)
            out.append(row)
    return out


class State:
    def __init__(self, path):
        self.path = path
        self.data = {}
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as handle:
                    self.data = json.load(handle)
            except (OSError, ValueError):
                self.data = {}

    def map(self, name):
        return self.data.setdefault(name, {})

    def save(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(self.data, handle, indent=1, sort_keys=True)


class Ctx:
    def __init__(self):
        self.problems = []

    def note(self, message):
        self.problems.append(message)
        print("    ! " + message)


STAGES = []


def stage(fn):
    STAGES.append(fn)
    return fn


# ---------------------------------------------------------------------------
# 1. school profile / system config
# ---------------------------------------------------------------------------


@stage
def stage_config(api, state, ctx):
    from core.models import SystemConfig

    cfg = SystemConfig.objects.first()
    if cfg is None:
        ctx.note("local SystemConfig row missing")
        return
    payload = {
        "platformName": cfg.platform_name,
        "address": cfg.school_address,
        "phone": cfg.school_phone,
        "eiinNumber": cfg.eiin_number,
        "schoolStartTime": cfg.school_start_time or "",
        "schoolEndTime": cfg.school_end_time or "",
        "lateTime": cfg.late_time or "",
        "lateMinutes": cfg.late_minutes,
        "staffLateMinutes": cfg.staff_late_minutes,
        "staffOwnTimes": cfg.staff_own_times,
        "staffLateDaysPerCut": cfg.staff_late_days_per_cut,
        "staffLateCutMode": cfg.staff_late_cut_mode,
        "cardCooldownMinutes": cfg.card_cooldown_minutes,
        "autoCloseEnabled": cfg.auto_close_enabled,
        "autoCloseMinutes": cfg.auto_close_minutes,
        "staffAutoCloseEnabled": cfg.staff_auto_close_enabled,
        "staffAutoCloseMinutes": cfg.staff_auto_close_minutes,
        "weeklyHolidays": cfg.weekly_holidays or [],
        "holidays": cfg.holiday_dates or [],
        "supportEmail": cfg.support_email,
        "defaultSeatLimit": cfg.default_seat_limit,
        "inviteOnly": cfg.invite_only,
        "maintenanceMode": cfg.maintenance_mode,
        "resultSmsMode": cfg.result_sms_mode,
        "entrySmsEnabled": cfg.entry_sms_enabled,
        "exitSmsEnabled": cfg.exit_sms_enabled,
        "adminFiltersEnabled": cfg.admin_filters_enabled,
        # kept on "admin" while the import runs so exams can carry their
        # subject rows; restored by the finalize stage.
        "examEntryMode": "admin",
        "examCombinedSitting": cfg.exam_combined_sitting,
    }
    api.call("PATCH", "/system/config", payload)
    print(f"    config: {cfg.platform_name!r} pushed")


# ---------------------------------------------------------------------------
# 2. sessions, classes, sections, departments, subjects
# ---------------------------------------------------------------------------


@stage
def stage_meta(api, state, ctx):
    from academics.models import AcademicSession, Department, Section, Subject, Unit

    sessions = state.map("sessions")
    classes = state.map("classes")
    sections = state.map("sections")
    departments = state.map("departments")
    subjects = state.map("subjects")

    existing = {row["label"]: row["id"] for row in api.call("GET", "/meta/sessions")}
    for row in AcademicSession.objects.order_by("pk"):
        if row.label in existing:
            sessions[row.public_id] = existing[row.label]
            continue
        data = api.call(
            "POST",
            "/meta/sessions",
            {
                "label": row.label,
                "startDate": iso(row.start_date) or None,
                "endDate": iso(row.end_date) or None,
                "isCurrent": row.is_current,
            },
        )
        sessions[row.public_id] = data["id"]
    print(f"    sessions: {len(sessions)} mapped")

    existing = {row["label"]: row["id"] for row in api.call("GET", "/meta/classes")}
    for row in Unit.objects.order_by("sort_order", "pk"):
        if row.label in existing:
            classes[row.public_id] = existing[row.label]
            continue
        payload = {
            "label": row.label,
            "sortOrder": row.sort_order,
            "hasDepartments": row.has_departments,
            "startTime": hhmm(row.start_time) or "",
            "endTime": hhmm(row.end_time) or "",
            "sections": [s.label for s in row.sections.all().order_by("pk")],
            "departments": [d.label for d in row.departments.all().order_by("pk")],
        }
        if row.late_minutes is not None:
            payload["lateMinutes"] = row.late_minutes
        data = api.call("POST", "/meta/classes", payload)
        classes[row.public_id] = data["id"]
    print(f"    classes: {len(classes)} mapped")

    for row in Unit.objects.order_by("pk"):
        unit_id = classes.get(row.public_id)
        if not unit_id:
            continue
        for sec in api.call("GET", f"/meta/sections?unitId={unit_id}"):
            sections[f"{row.public_id}|{sec['label']}"] = sec["id"]
        for dep in api.call("GET", f"/meta/departments?unitId={unit_id}"):
            departments[f"{row.public_id}|{dep['label']}"] = dep["id"]
    print(f"    sections: {len(sections)} mapped, departments: {len(departments)} mapped")

    existing = {
        (row["classId"], row["label"]): row["id"] for row in api.call("GET", "/meta/subjects")
    }
    for row in Subject.objects.select_related("unit", "department").order_by("pk"):
        unit_id = classes.get(row.unit.public_id) if row.unit else None
        key = (unit_id, row.label)
        if key in existing:
            subjects[row.public_id] = existing[key]
            continue
        payload = {"label": row.label}
        if unit_id:
            payload["unitId"] = unit_id
        if row.department:
            dep_id = departments.get(f"{row.unit.public_id}|{row.department.label}")
            if dep_id:
                payload["departmentId"] = dep_id
        data = api.call("POST", "/meta/subjects", payload)
        subjects[row.public_id] = data["id"]
    print(f"    subjects: {len(subjects)} mapped")


# ---------------------------------------------------------------------------
# 3. fee heads + named fee catalog
# ---------------------------------------------------------------------------


@stage
def stage_fees(api, state, ctx):
    from academics.models import Unit
    from finance.models import FeeHead, FeeItem

    classes = state.map("classes")
    departments = state.map("departments")
    sections = state.map("sections")
    items_map = state.map("fee_items")

    heads = {row["label"].lower() for row in api.call("GET", "/fees/heads")}
    added = 0
    for row in FeeHead.objects.order_by("pk"):
        if row.label.lower() in heads:
            continue
        api.call("POST", "/fees/heads", {"label": row.label})
        added += 1
    print(f"    fee heads: {added} created")

    def scope_of(item):
        return (
            item.unit.public_id if item.unit else "",
            item.department.label if item.department else "",
            item.section.label if item.section else "",
            item.name.strip().lower(),
        )

    local = list(FeeItem.objects.select_related("unit", "department", "section"))
    local_by_scope = defaultdict(list)
    for item in local:
        local_by_scope[(item.unit.public_id if item.unit else "", item.department.label if item.department else "", item.section.label if item.section else "")].append(item)

    # what is already on prod (by class, all scopes)
    prod_keys = set()
    for unit in Unit.objects.order_by("pk"):
        class_id = classes.get(unit.public_id)
        if not class_id:
            continue
        for row in api.call("GET", f"/fees/catalog?classId={class_id}&all=1"):
            prod_keys.add((unit.public_id, row.get("department") or "", row.get("section") or "", (row.get("name") or "").strip().lower()))

    created = 0
    for (lunit, dep, sec), rows in local_by_scope.items():
        class_id = classes.get(lunit)
        if not class_id:
            ctx.note(f"fee catalog: class {lunit} not mapped")
            continue
        missing = [r for r in rows if (lunit, dep, sec, r.name.strip().lower()) not in prod_keys]
        if not missing:
            continue
        payload = {"classId": class_id, "fees": []}
        dep_id = departments.get(f"{lunit}|{dep}") if dep else ""
        sec_id = sections.get(f"{lunit}|{sec}") if sec else ""
        if dep_id:
            payload["departmentId"] = dep_id
        if sec_id:
            payload["sectionId"] = sec_id
        for row in missing:
            payload["fees"].append(
                {
                    "name": row.name,
                    "amount": flt(row.amount),
                    "cycleDays": row.cycle_days,
                    "isActive": row.is_active,
                }
            )
        api.call("PUT", "/fees/catalog", payload)
        created += len(missing)
    print(f"    fee catalog: {created} rows created")

    # re-read to learn the prod ids (needed by the student fee snapshot)
    for unit in Unit.objects.order_by("pk"):
        class_id = classes.get(unit.public_id)
        if not class_id:
            continue
        rows = api.call("GET", f"/fees/catalog?classId={class_id}&all=1")
        prod = {(r.get("department") or "", r.get("section") or "", (r.get("name") or "").strip().lower()): r["id"] for r in rows}
        for item in local_by_scope_items(local, unit.public_id):
            dep = item.department.label if item.department else ""
            sec = item.section.label if item.section else ""
            pid = prod.get((dep, sec, item.name.strip().lower()))
            if pid:
                items_map[item.public_id] = pid
    print(f"    fee catalog: {len(items_map)} ids mapped")


def local_by_scope_items(items, unit_public_id):
    return [i for i in items if i.unit and i.unit.public_id == unit_public_id]


# ---------------------------------------------------------------------------
# 4. salary types (payroll master)
# ---------------------------------------------------------------------------


@stage
def stage_salary_types(api, state, ctx):
    from staff.models import SalaryType

    mapping = state.map("salary_types")
    existing = {row["name"].lower(): row["id"] for row in api.call("GET", "/salary-types")}
    for row in SalaryType.objects.order_by("pk"):
        if row.name.lower() in existing:
            mapping[row.public_id] = existing[row.name.lower()]
            continue
        data = api.call(
            "POST", "/salary-types", {"name": row.name, "description": row.description}
        )
        mapping[row.public_id] = data["id"]
    print(f"    salary types: {len(mapping)} mapped")


# ---------------------------------------------------------------------------
# 5. teachers + teacher-subject assignments
# ---------------------------------------------------------------------------


@stage
def stage_teachers(api, state, ctx):
    from staff.models import Teacher

    mapping = state.map("teachers")
    salary_types = state.map("salary_types")
    existing = get_all(api, "/teachers")
    by_phone = {}
    by_name = {}
    for row in existing:
        phone = (row.get("phone") or "").strip()
        if phone:
            by_phone[phone] = row["id"]
        by_name[(row.get("name") or "").strip()] = row["id"]

    for row in Teacher.objects.order_by("pk"):
        phone = (row.phone or "").strip()
        if phone and phone in by_phone:
            mapping[row.public_id] = by_phone[phone]
            continue
        if row.name in by_name:
            mapping[row.public_id] = by_name[row.name]
            continue
        extra = row.extra if isinstance(row.extra, dict) else {}
        payroll = extra.get("payroll") if isinstance(extra.get("payroll"), dict) else {}
        payload = {
            "name": row.name,
            "phone": row.phone,
            "designation": row.designation,
            "kind": row.kind,
            "cardId": row.card_id,
            "joiningDate": iso(row.joining_date) or None,
            "salaryType": payroll.get("salaryType") or "fixed",
            "basicSalary": flt(row.basic_salary),
            "extraAllowance": flt(row.extra_allowance),
            "overtimeRate": flt(payroll.get("overtimeRate")),
            "pfPercent": flt(payroll.get("pfPercent")),
            "loanDeduction": flt(payroll.get("loanDeduction")),
            "workingDays": row.working_days,
            "perDaySalary": flt(row.per_day_salary),
            "status": row.status,
            "baseTime": hhmm(row.base_time),
            "endTime": hhmm(row.end_time),
            "profile": row.profile if isinstance(row.profile, dict) else {},
            "extra": extra,
        }
        if row.pay_type and salary_types.get(row.pay_type.public_id):
            payload["payTypeId"] = salary_types[row.pay_type.public_id]
        data = api.call("POST", "/teachers", payload)
        mapping[row.public_id] = data["id"]
    print(f"    teachers: {len(mapping)} mapped")


@stage
def stage_teacher_subjects(api, state, ctx):
    from staff.models import TeacherSubject

    teachers = state.map("teachers")
    subjects = state.map("subjects")
    existing = {
        (row.get("teacherId"), row.get("subjectId")) for row in api.call("GET", "/teacher-subjects")
    }
    added = skipped = 0
    for row in TeacherSubject.objects.select_related("teacher", "subject").order_by("pk"):
        teacher_id = teachers.get(row.teacher.public_id)
        subject_id = subjects.get(row.subject.public_id)
        if not teacher_id or not subject_id:
            skipped += 1
            continue
        if (teacher_id, subject_id) in existing:
            continue
        try:
            api.call("POST", "/teacher-subjects", {"teacherId": teacher_id, "subjectId": subject_id})
            added += 1
        except ApiError as exc:
            skipped += 1
            ctx.note(f"teacher-subject {row.teacher.name}/{row.subject.label}: {exc}")
    print(f"    teacher subjects: {added} assigned, {skipped} skipped")


# ---------------------------------------------------------------------------
# 6. students (guardian, subjects, fee snapshot and enrollment ride along)
# ---------------------------------------------------------------------------


@stage
def stage_students(api, state, ctx):
    from students.models import Student

    classes = state.map("classes")
    sections = state.map("sections")
    departments = state.map("departments")
    sessions = state.map("sessions")
    fee_items = state.map("fee_items")
    mapping = state.map("students")

    existing = {}
    for row in get_all(api, "/students"):
        existing[(row.get("name"), row.get("roll"), row.get("classId"))] = str(row["id"])

    created = reused = 0
    for row in (
        Student.objects.select_related("unit", "section", "department", "guardian")
        .prefetch_related("studentsubjects__subject", "fee_breakdown", "enrollments__session")
        .order_by("pk")
    ):
        unit_id = classes.get(row.unit.public_id) if row.unit else None
        if not unit_id:
            ctx.note(f"student {row.pk} {row.name}: class not mapped")
            continue
        key = (row.name, str(row.roll) if row.roll is not None else None, unit_id)
        if key in existing:
            mapping[str(row.pk)] = existing[key]
            reused += 1
            continue
        guardian = getattr(row, "guardian", None)
        enrollment = row.enrollments.first()
        subjects = {
            item.subject.label: flt(item.amount)
            for item in row.studentsubjects.all()
            if item.subject
        }
        dues = []
        for fee in row.fee_breakdown.all():
            dues.append(
                {
                    "name": fee.fee_name or fee.fee_type,
                    "amount": flt(fee.amount),
                    "dueFor": iso(fee.due_for),
                    "source": fee.source,
                    "feeItemId": fee_items.get(fee.fee_item.public_id, "") if fee.fee_item else "",
                }
            )
        payload = {
            "name": row.name,
            "gender": row.gender,
            "status": row.status,
            "unitId": unit_id,
            "roll": str(row.roll) if row.roll is not None else "",
            "cardId": row.card_id,
            "dateOfBirth": iso(row.date_of_birth) or None,
            "bloodGroup": row.blood_group or "",
            "address": row.address,
            "instituteName": row.institute_name,
            "guardianName": guardian.name if guardian else "",
            "guardianPhone": guardian.phone if guardian else "",
            "guardianPhone2": guardian.phone2 if guardian else "",
            "subjects": subjects,
            "feeDues": dues,
            "totalAmount": flt(row.total_amount),
        }
        if row.section:
            section_id = sections.get(f"{row.unit.public_id}|{row.section.label}")
            if section_id:
                payload["batchId"] = section_id
        if row.department:
            dep_id = departments.get(f"{row.unit.public_id}|{row.department.label}")
            if dep_id:
                payload["departmentId"] = dep_id
        if enrollment:
            session_id = sessions.get(enrollment.session.public_id)
            if session_id:
                payload["sessionId"] = session_id
        data = api.call("POST", "/students", payload)
        mapping[str(row.pk)] = str(data["id"])
        created += 1
        if created % 25 == 0:
            print(f"      ... {created} students pushed")
    print(f"    students: {created} created, {reused} already present")


# ---------------------------------------------------------------------------
# 7. student attendance (day rosters)
# ---------------------------------------------------------------------------


@stage
def stage_attendance(api, state, ctx):
    from attendance.models import StudentAttendance

    classes = state.map("classes")
    students = state.map("students")

    groups = defaultdict(list)
    for row in StudentAttendance.objects.order_by("date", "pk"):
        if not row.unit_id:
            continue
        groups[(row.date, row.unit.public_id)].append(row)

    saved = skipped = 0
    for (day, unit_public_id), rows in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        class_id = classes.get(unit_public_id)
        if not class_id:
            skipped += len(rows)
            continue
        marks = []
        for row in rows:
            student_id = students.get(str(row.student_id))
            if not student_id:
                skipped += 1
                continue
            mark = {"studentId": student_id, "status": row.status}
            if row.entry_time:
                mark["entryTime"] = row.entry_time.strftime("%H:%M")
            if row.exit_time:
                mark["exitTime"] = row.exit_time.strftime("%H:%M")
            marks.append(mark)
        for start in range(0, len(marks), 400):
            api.call(
                "POST",
                "/attendance",
                {
                    "date": iso(day),
                    "unitId": class_id,
                    "marks": marks[start : start + 400],
                    "force": True,
                },
            )
            saved += len(marks[start : start + 400])
    print(f"    student attendance: {saved} rows saved, {skipped} skipped")


# ---------------------------------------------------------------------------
# 8. exams + result entries
# ---------------------------------------------------------------------------


@stage
def stage_exams(api, state, ctx):
    from exams.models import Exam

    classes = state.map("classes")
    sections = state.map("sections")
    departments = state.map("departments")
    students = state.map("students")
    mapping = state.map("exams")

    existing = {}
    for row in get_all(api, "/results"):
        existing[(row.get("name"), row.get("classId"), row.get("examDate"))] = str(row["id"])

    for exam in Exam.objects.prefetch_related("subjects", "entries").order_by("pk"):
        class_id = classes.get(exam.unit.public_id) if exam.unit else None
        if not class_id:
            ctx.note(f"exam {exam.pk} {exam.name}: class not mapped")
            continue
        key = (exam.name, class_id, iso(exam.exam_date))
        if key in existing:
            mapping[str(exam.pk)] = existing[key]
            exam_pk = existing[key]
        else:
            subjects = [s for s in exam.subjects.all() if flt(s.full_marks) > 0]
            dropped = exam.subjects.count() - len(subjects)
            if dropped:
                ctx.note(f"exam {exam.pk} {exam.name}: {dropped} unconfigured subject rows dropped")
            if not subjects:
                ctx.note(f"exam {exam.pk} {exam.name}: no configured subjects, skipped")
                continue
            payload = {
                "name": exam.name,
                "examDate": iso(exam.exam_date),
                "unitId": class_id,
                "subjects": [
                    {
                        "name": s.name,
                        "fullMarks": flt(s.full_marks),
                        "passMarks": flt(s.pass_marks),
                        "cqFull": flt(s.cq_full),
                        "cqPass": flt(s.cq_pass),
                        "mcqFull": flt(s.mcq_full),
                        "mcqPass": flt(s.mcq_pass),
                        "passRule": s.pass_rule,
                    }
                    for s in subjects
                ],
            }
            if exam.section:
                section_id = sections.get(f"{exam.unit.public_id}|{exam.section.label}")
                if section_id:
                    payload["sectionId"] = section_id
            if exam.department:
                dep_id = departments.get(f"{exam.unit.public_id}|{exam.department.label}")
                if dep_id:
                    payload["departmentId"] = dep_id
            data = api.call("POST", "/results", payload)
            exam_pk = str(data["id"])
            mapping[str(exam.pk)] = exam_pk

        # marks
        rows = defaultdict(list)
        for entry in exam.entries.all():
            student_id = students.get(str(entry.student_id))
            if not student_id:
                continue
            cq, mcq = flt(entry.cq_marks), flt(entry.mcq_marks)
            total = flt(entry.marks_obtained)
            mark = {"name": entry.subject.name, "absent": bool(entry.absent)}
            if not entry.absent and abs((cq + mcq) - total) > 0.001:
                mark["total"] = total
            else:
                mark["cq"] = cq
                mark["mcq"] = mcq
            rows[student_id].append(mark)
        entries = [{"studentId": sid, "marks": marks} for sid, marks in rows.items()]
        saved = 0
        for start in range(0, len(entries), 100):
            chunk = entries[start : start + 100]
            data = api.call("POST", f"/results/{exam_pk}/entries", {"entries": chunk})
            saved += int((data or {}).get("saved") or 0)
        if exam.status == "published":
            api.call("PATCH", f"/results/{exam_pk}", {"status": "published"})
        print(f"    exam {exam.pk} {exam.name!r}: {len(entries)} students, {saved} marks")


# ---------------------------------------------------------------------------
# 9. fee receipts (ledger rows are posted by the API itself)
# ---------------------------------------------------------------------------


@stage
def stage_payments(api, state, ctx):
    from finance.models import Payment

    students = state.map("students")
    fee_items = state.map("fee_items")

    def receipt_key(student_id, row):
        return (
            str(student_id),
            iso(row.payment_date),
            (row.fee_type or "").strip(),
            round(flt(row.amount), 2),
            round(flt(row.paid), 2),
            round(flt(row.discount), 2),
        )

    # a re-run must not double-post receipts: match on the money + day. Two
    # genuine receipts can look identical, so compare counts instead of
    # skipping every row whose key is already present.
    remote_count = defaultdict(int)
    for remote in get_payments(api):
        remote_count[
            (
                str(remote.get("studentId")),
                str(remote.get("paymentDate") or "")[:10],
                (remote.get("feeType") or "").strip(),
                round(flt(remote.get("amount")), 2),
                round(flt(remote.get("paid")), 2),
                round(flt(remote.get("discount")), 2),
            )
        ] += 1
    matched = defaultdict(int)

    done = failed = reused = 0
    for row in Payment.objects.select_related("student", "payment_method").order_by("payment_date", "pk"):
        student_id = students.get(str(row.student_id))
        if not student_id:
            failed += 1
            ctx.note(f"payment {row.receipt_number}: student {row.student_id} not mapped")
            continue
        key = receipt_key(student_id, row)
        if matched[key] < remote_count.get(key, 0):
            matched[key] += 1
            reused += 1
            continue
        payload = {
            "studentId": student_id,
            "feeType": row.fee_type,
            "amount": flt(row.amount),
            "discount": flt(row.discount),
            "paid": flt(row.paid),
            "paymentDate": iso(row.payment_date),
            "paymentMethod": row.payment_method.type if row.payment_method else "cash",
            "paymentMonths": row.payment_months or [],
            "collectorName": row.collector_name or "Admin",
            "notes": row.notes or "",
        }
        if row.breakdown:
            clean = []
            for part in row.breakdown:
                if not isinstance(part, dict):
                    continue
                item = {
                    "feeType": part.get("feeType") or "",
                    "amount": flt(part.get("amount")),
                    "paid": flt(part.get("paid")),
                }
                if part.get("dueFor"):
                    item["dueFor"] = str(part["dueFor"])[:10]
                if part.get("feeItemId") and fee_items.get(part["feeItemId"]):
                    item["feeItemId"] = fee_items[part["feeItemId"]]
                clean.append(item)
            if clean:
                payload["breakdown"] = clean
        try:
            api.call("POST", "/payments", payload)
            done += 1
        except ApiError as exc:
            failed += 1
            ctx.note(f"payment {row.receipt_number}: {exc}")
        if done % 100 == 0:
            print(f"      ... {done} receipts pushed")
    print(f"    payments: {done} created, {reused} already present, {failed} failed")


@stage
def stage_student_totals(api, state, ctx):
    """Pin the admission-time totals the local rows carry (paid is recalculated
    by the receipts, so this only needs to run after the payments stage)."""
    from students.models import Student

    students = state.map("students")
    done = 0
    for row in Student.objects.order_by("pk"):
        student_id = students.get(str(row.pk))
        if not student_id:
            continue
        api.call(
            "PATCH",
            f"/students/{student_id}",
            {"totalAmount": flt(row.total_amount), "paidAmount": flt(row.paid_amount)},
        )
        done += 1
    print(f"    student totals: {done} pinned")


# ---------------------------------------------------------------------------
# 10. payroll sheets (generated month by month, then corrected row by row)
# ---------------------------------------------------------------------------


@stage
def stage_salary(api, state, ctx):
    from finance.models import SalaryRecord

    teachers = state.map("teachers")
    records = list(SalaryRecord.objects.select_related("employee", "teacher").order_by("year", "month", "pk"))
    if not records:
        print("    salary: nothing to push")
        return
    groups = defaultdict(list)
    for row in records:
        groups[(row.year, row.month)].append(row)

    for (year, month), rows in sorted(groups.items()):
        overrides = []
        for row in rows:
            teacher_id = teachers.get(row.teacher.public_id) if row.teacher else None
            if not teacher_id:
                continue
            overrides.append(
                {
                    "teacherId": teacher_id,
                    "basic": flt(row.basic),
                    "allowance": flt(row.allowance),
                    "bonus": flt(row.bonus),
                    "deduction": flt(row.deduction),
                }
            )
        api.call(
            "POST",
            "/salary/generate-month",
            {"month": month, "year": year, "rows": overrides},
        )
        sheets = get_all(api, "/salary", month=month, year=year)
        by_teacher = {s.get("teacherId"): s for s in sheets}
        wanted = set()
        for row in rows:
            teacher_id = teachers.get(row.teacher.public_id) if row.teacher else None
            sheet = by_teacher.get(teacher_id)
            if not sheet:
                ctx.note(f"salary {month}/{year} {row.employee.name}: sheet missing")
                continue
            wanted.add(sheet["id"])
            api.call(
                "PATCH",
                f"/salary/{sheet['id']}",
                {
                    "basic": flt(row.basic),
                    "allowance": flt(row.allowance),
                    "bonus": flt(row.bonus),
                    "deduction": flt(row.deduction),
                    "attendanceDays": row.attendance_days,
                    "presentDays": row.present_days,
                    "absentDays": row.absent_days,
                    "lateDays": row.late_days,
                    "paymentDate": iso(row.payment_date) or None,
                    "status": row.status,
                    "notes": row.notes,
                },
            )
        for sheet in sheets:
            if sheet["id"] not in wanted:
                api.call("DELETE", f"/salary/{sheet['id']}")
                ctx.note(f"salary {month}/{year}: removed extra sheet for {sheet.get('employeeName')}")
        print(f"    salary {month}/{year}: {len(wanted)} sheets")


# ---------------------------------------------------------------------------
# 11. staff attendance (after payroll so employees exist)
# ---------------------------------------------------------------------------


@stage
def stage_staff_attendance(api, state, ctx):
    from attendance.models import StaffAttendance
    from staff.models import Employee, Teacher

    teachers = state.map("teachers")
    teacher_names = {t.public_id: t.name for t in Teacher.objects.all()}
    employees = {e["name"]: e["id"] for e in get_all(api, "/employees")}

    groups = defaultdict(list)
    for row in StaffAttendance.objects.order_by("date", "pk"):
        groups[row.date].append(row)

    saved = skipped = 0
    for day, rows in sorted(groups.items()):
        marks = []
        for row in rows:
            if row.staff_type == "teacher" or row.staff_id.startswith("tch_"):
                staff_id = teachers.get(row.staff_id)
                staff_type = "teacher"
            else:
                staff_id = employees.get(row.staff_id)
                staff_type = "staff"
            if not staff_id:
                # local rows for staff-type teachers store the teacher id
                name = teacher_names.get(row.staff_id)
                staff_id = employees.get(name) if name else None
                staff_type = "staff"
            if not staff_id:
                skipped += 1
                continue
            mark = {"staffId": staff_id, "staffType": staff_type, "status": row.status}
            if row.entry_time:
                mark["entryTime"] = row.entry_time.strftime("%H:%M")
            if row.exit_time:
                mark["exitTime"] = row.exit_time.strftime("%H:%M")
            marks.append(mark)
        if marks:
            api.call("POST", "/staff-attendance/bulk", {"date": iso(day), "marks": marks})
            saved += len(marks)
    print(f"    staff attendance: {saved} rows saved, {skipped} skipped")


# ---------------------------------------------------------------------------
# 12. events + sms templates
# ---------------------------------------------------------------------------


@stage
def stage_events(api, state, ctx):
    from events.models import Event

    existing = {(row.get("title"), row.get("eventDate")) for row in api.call("GET", "/events")}
    added = 0
    for row in Event.objects.order_by("pk"):
        if (row.title, iso(row.event_date)) in existing:
            continue
        api.call(
            "POST",
            "/events",
            {
                "title": row.title,
                "description": row.description,
                "eventDate": iso(row.event_date),
                "publishDate": iso(row.publish_date) or None,
                "type": row.type,
                "location": row.location,
                "audience": row.audience,
                "status": row.status,
            },
        )
        added += 1
    print(f"    events: {added} created")


@stage
def stage_sms(api, state, ctx):
    from sms.models import SmsTemplate

    existing = {row["name"] for row in api.call("GET", "/sms/templates")}
    added = 0
    for row in SmsTemplate.objects.order_by("pk"):
        if row.name in existing:
            continue
        api.call("POST", "/sms/templates", {"name": row.name, "type": row.type, "body": row.body})
        added += 1
    print(f"    sms templates: {added} created")


# ---------------------------------------------------------------------------
# 13. online admission applications
# ---------------------------------------------------------------------------


@stage
def stage_admissions(api, state, ctx):
    from admissions.models import AdmissionApplication

    classes = state.map("classes")
    sections = state.map("sections")
    departments = state.map("departments")
    students = state.map("students")

    existing = {(row.get("name"), row.get("guardianPhone")): row for row in get_all(api, "/admission-applications")}
    added = 0
    for row in AdmissionApplication.objects.order_by("pk"):
        key = (row.name, row.guardian_phone)
        if key in existing:
            continue
        payload = {
            "name": row.name,
            "gender": row.gender,
            "guardianName": row.guardian_name,
            "guardianPhone": row.guardian_phone,
            "guardianPhone2": row.guardian_phone2,
            "address": row.address,
            "dateOfBirth": iso(row.date_of_birth) or None,
            "bloodGroup": row.blood_group or "",
            "classId": classes.get(row.unit.public_id) if row.unit else "",
            "elapsedMs": 5000,
        }
        if row.section:
            payload["sectionId"] = sections.get(f"{row.unit.public_id}|{row.section.label}") or ""
        if row.department:
            payload["departmentId"] = departments.get(f"{row.unit.public_id}|{row.department.label}") or ""
        try:
            api.call("POST", "/public/admission-applications", payload)
            added += 1
        except ApiError as exc:
            ctx.note(f"admission {row.application_no}: {exc}")
            continue
        # status: pending / approved / rejected via the review endpoint
        if row.status != "pending":
            created = {
                (r.get("name"), r.get("guardianPhone")): r
                for r in get_all(api, "/admission-applications")
            }.get(key)
            if not created:
                ctx.note(f"admission {row.application_no}: created row not found for status sync")
                continue
            if row.status == "admitted" and row.converted_student_id:
                student_id = students.get(str(row.converted_student_id))
                if student_id:
                    api.call("PATCH", f"/admission-applications/{created['id']}/convert", {"studentId": int(student_id)})
                    continue
            api.call(
                "PATCH",
                f"/admission-applications/{created['id']}/status",
                {"status": "approved", "reviewNote": row.review_note},
            )
    print(f"    admissions: {added} created")


# ---------------------------------------------------------------------------
# 14. public website content
# ---------------------------------------------------------------------------


def camel(name):
    parts = name.split("_")
    return parts[0] + "".join(part.title() for part in parts[1:])


def website_payload(obj, skip=()):
    payload = {}
    for field in obj._meta.fields:
        name = field.name
        if name in ("id", "created_at", "updated_at") or name in skip:
            continue
        value = getattr(obj, name)
        if isinstance(value, datetime.datetime):
            value = value.isoformat()
        elif isinstance(value, datetime.date):
            value = value.isoformat()
        elif hasattr(value, "pk"):  # FK: send the pk, the views take ids
            value = value.pk
        payload[camel(name)] = value
    return payload


FILE_FIELDS = (
    "image",
    "photo",
    "cover",
    "hero_image",
    "brochure",
    "logo",
    "logo_full",
    "favicon",
    "og_image",
    "footer_logo",
    "footer_logo_full",
    "about_image",
    "cta_image",
)


@stage
def stage_website(api, state, ctx):
    from website.models import (
        AboutContent,
        AdmissionContent,
        Campus,
        CommitteeMember,
        ContactInfo,
        CustomPage,
        DigiClassContent,
        DigiClassItem,
        DigiClassSection,
        GalleryAlbum,
        HeroSlide,
        HomeContent,
        SiteFaq,
        SiteFeature,
        SiteMessage,
        SiteNewsEvent,
        SiteNotice,
        SiteStat,
        SiteTestimonial,
        Trustee,
        WebsiteConfig,
        WebPageCopy,
    )

    # -- singletons ---------------------------------------------------
    cfg = WebsiteConfig.objects.filter(pk=1).first()
    if cfg:
        payload = website_payload(cfg, skip=FILE_FIELDS + ("content_version", "nav_nesting", "nav_labels", "hidden_nav_keys", "footer_sections"))
        payload.update(
            {
                "hiddenNavKeys": cfg.hidden_nav_keys or [],
                "navNesting": cfg.nav_nesting or {},
                "navLabels": cfg.nav_labels or {},
                "footerSections": cfg.footer_sections or {},
            }
        )
        payload["whatsapp"] = cfg.whatsapp_number
        api.call("PUT", "/website/config", payload)
        print("    website config: pushed")

    home = HomeContent.objects.filter(pk=1).first()
    if home:
        payload = website_payload(home, skip=FILE_FIELDS + ("section_order", "message_teaser_role", "map_campus"))
        payload["sectionOrder"] = home.section_order or []
        payload["messageTeaserRole"] = home.message_teaser_role or ""
        payload["sections"] = {
            "hero": home.show_hero,
            "admission": home.show_admission,
            "stats": home.show_stats,
            "about": home.show_about,
            "messages": home.show_messages,
            "features": home.show_features,
            "noticeBoard": home.show_notice_board,
            "testimonials": home.show_testimonials,
            "campuses": home.show_campuses,
            "maps": home.show_maps,
            "gallery": home.show_gallery,
            "faq": home.show_faq,
            "cta": home.show_cta,
        }
        api.call("PUT", "/website/home", payload)
        print("    website home: pushed")

    about = AboutContent.objects.filter(pk=1).first()
    if about:
        api.call("PUT", "/website/about", website_payload(about, skip=FILE_FIELDS))
        print("    website about: pushed")

    admission = AdmissionContent.objects.filter(pk=1).first()
    if admission:
        api.call("PUT", "/website/admission", website_payload(admission, skip=FILE_FIELDS))
        print("    website admission: pushed")

    page_copy = WebPageCopy.objects.filter(pk=1).first()
    if page_copy:
        api.call("POST", "/website/page-copy", website_payload(page_copy))
        print("    website page copy: pushed")

    digi = DigiClassContent.objects.filter(pk=1).first()
    if digi:
        api.call("PUT", "/website/digi-class", website_payload(digi, skip=FILE_FIELDS))
        print("    website digi class: pushed")

    contact = ContactInfo.objects.filter(pk=1).first()
    if contact:
        api.call("PUT", "/website/contact", website_payload(contact))
        print("    website contact: pushed")

    # -- repeatable lists ---------------------------------------------
    def push_list(path, model, key_fields, label, order_by="pk", transform=None, skip=FILE_FIELDS, create_path=None):
        rows = get_all(api, path, all=1)
        seen = set()
        for row in rows:
            seen.add(tuple(str(row.get(k) or "") for k in key_fields))
        added = 0
        for obj in model.objects.order_by(order_by):
            key = tuple(str(getattr(obj, f) or "") for f in key_fields)
            if key in seen:
                continue
            payload = website_payload(obj, skip=skip)
            if transform:
                payload = transform(obj, payload)
            try:
                api.call("POST", create_path or path, payload)
                added += 1
            except ApiError as exc:
                ctx.note(f"{label} {key}: {exc}")
        print(f"    {label}: {added} created")

    push_list("/website/slides", HeroSlide, ("title",), "website slides", "sort_order")
    push_list("/website/stats", SiteStat, ("label",), "website stats", "sort_order")
    push_list("/website/notices", SiteNotice, ("text",), "website notices", "sort_order")
    push_list("/website/news-events", SiteNewsEvent, ("title",), "website news/events", "-event_date")
    push_list("/website/features", SiteFeature, ("title",), "website features", "sort_order")
    push_list("/website/testimonials", SiteTestimonial, ("name",), "website testimonials", "sort_order")
    push_list("/website/faq", SiteFaq, ("question",), "website faq", "sort_order")
    push_list("/website/campuses", Campus, ("name",), "website campuses", "sort_order")
    push_list("/website/committee", CommitteeMember, ("name", "position"), "website committee", "sort_order")
    push_list("/website/trustees", Trustee, ("name",), "website trustees", "sort_order")
    push_list("/website/messages", SiteMessage, ("role",), "website messages", "sort_order")
    push_list("/website/albums", GalleryAlbum, ("title",), "website albums", "sort_order", create_path="/website/albums/0")
    push_list("/website/pages", CustomPage, ("slug",), "website pages", "sort_order")

    # digi-class sections first (items point at their key)
    existing_sections = {
        (row.get("title") or ""): row for row in get_all(api, "/website/digi-class/sections")
    }
    section_keys = {}
    for obj in DigiClassSection.objects.order_by("sort_order", "pk"):
        row = existing_sections.get(obj.title)
        if row:
            section_keys[obj.key] = row.get("key") or row.get("id")
            continue
        payload = website_payload(obj, skip=("key",))
        data = api.call("POST", "/website/digi-class/sections", payload)
        section_keys[obj.key] = (data or {}).get("key") or (data or {}).get("id")
    print(f"    website digi sections: {len(section_keys)} mapped")

    existing_items = {(row.get("title") or "") for row in get_all(api, "/website/digi-class/items")}
    added = 0
    for obj in DigiClassItem.objects.order_by("sort_order", "pk"):
        if obj.title in existing_items:
            continue
        payload = website_payload(obj, skip=FILE_FIELDS + ("group",))
        group_key = section_keys.get(obj.group or "")
        if group_key:
            payload["group"] = group_key
        try:
            api.call("POST", "/website/digi-class/items", payload)
            added += 1
        except ApiError as exc:
            ctx.note(f"digi item {obj.title}: {exc}")
    print(f"    website digi items: {added} created")


# ---------------------------------------------------------------------------
# 15. restore the switches the import had to hold back
# ---------------------------------------------------------------------------


@stage
def stage_finalize(api, state, ctx):
    from core.models import SystemConfig

    cfg = SystemConfig.objects.first()
    if cfg is None:
        return
    api.call("PATCH", "/system/config", {"examEntryMode": cfg.exam_entry_mode})
    print(f"    final config: examEntryMode={cfg.exam_entry_mode}")


# ---------------------------------------------------------------------------
# driver
# ---------------------------------------------------------------------------


def main(argv=None):
    parser = argparse.ArgumentParser(description="Push local school data to the production API.")
    parser.add_argument("--base", default=os.environ.get("PROD_BASE", "https://schoolback1.shuvecchagroup.com"))
    parser.add_argument("--username", default=os.environ.get("PROD_USER", "admin"))
    parser.add_argument("--password", default=os.environ.get("PROD_PASS", ""))
    parser.add_argument("--stage", action="append", default=[], help="run only this stage (repeatable)")
    parser.add_argument("--from", dest="from_stage", default=None, help="start at this stage")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--reset-map", action="store_true", help="forget the local-id map")
    parser.add_argument("--list", action="store_true", help="print the stage order and exit")
    args = parser.parse_args(argv)
    if not args.password:
        parser.error("production password required: pass --password or set PROD_PASS")

    names = [fn.__name__.replace("stage_", "") for fn in STAGES]
    if args.list:
        print("\n".join(names))
        return 0

    if args.stage:
        unknown = [name for name in args.stage if name not in names]
        if unknown:
            parser.error(f"unknown stage(s): {', '.join(unknown)}; known: {', '.join(names)}")
        selected = [fn for fn in STAGES if fn.__name__.replace("stage_", "") in args.stage]
    elif args.from_stage:
        if args.from_stage not in names:
            parser.error(f"unknown stage: {args.from_stage}; known: {', '.join(names)}")
        selected = STAGES[names.index(args.from_stage) :]
    else:
        selected = list(STAGES)

    if args.reset_map and os.path.exists(MAP_PATH):
        os.remove(MAP_PATH)

    state = State(MAP_PATH)
    ctx = Ctx()
    api = Api(args.base, args.username, args.password, dry=args.dry_run)
    user = api.login()
    print(f"connected to {args.base} as {user.get('username') or args.username} ({user.get('role')})")

    started = time.time()
    for fn in selected:
        name = fn.__name__.replace("stage_", "")
        print(f"\n[{name}]")
        try:
            fn(api, state, ctx)
        except ApiError as exc:
            print(f"    FAILED: {exc}")
            state.save()
            return 1
        state.save()

    elapsed = time.time() - started
    print(
        f"\ndone in {elapsed:.0f}s — {api.requests} requests, {api.writes} writes, "
        f"{len(ctx.problems)} problems"
    )
    if ctx.problems:
        print("problems:")
        for problem in ctx.problems[:50]:
            print("  -", problem)
        if len(ctx.problems) > 50:
            print(f"  ... and {len(ctx.problems) - 50} more")
    return 0


if __name__ == "__main__":
    sys.exit(main())
