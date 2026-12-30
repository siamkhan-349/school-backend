"""School exams + results API (bare routes, envelope-wrapped).

Simple shape the Vue frontend reads — name/date/class/section/totals/status —
with none of the coaching template/OMR machinery. Lives beside the coaching
``ResultViewSet`` so old data keeps working while the school UI uses this.
"""

from django.db import transaction
from django.db.models import Prefetch, Q
from django.utils import timezone
from rest_framework.decorators import action
from rest_framework.viewsets import ModelViewSet

from core.api import EnvelopeMixin, EnvelopePagination, as_date_iso, ok
from core.models import SystemConfig
from core.permissions import ModuleGatePermission
from core.photos import photo_url
from core.school import alias_params, error, grade_from_marks
from staff.models import TeacherSubject
from students.models import Student, student_pks
from students.rolls import order_by_roll
from students.permissions import MANAGEMENT_ROLES

from .models import ExamSubject, Exam, ResultEntry
from .permissions import IsAdminOrSuperadmin


def exam_entry_mode():
    """Who fills subject rows institute-wide (super-admin switch).

    ``admin`` (default) keeps the classic flow; ``teacher`` lets the admin
    publish only the shell and each subject's teacher fills their own row;
    ``marks`` keeps the admin doing the subject setup and gives only the
    student marks entry to each subject's teacher. Teacher-side modes pause
    while the Teachers & Staff module is off — subject ownership lives on its
    teacher records — so exams behave as ``admin`` until it is back on.
    """
    from core.frontend_views import module_enabled

    if not module_enabled("staff"):
        return SystemConfig.ExamEntryMode.ADMIN
    config = SystemConfig.objects.filter(pk=1).first()
    if config:
        return config.exam_entry_mode
    return SystemConfig.ExamEntryMode.ADMIN


def _as_bool(value, default=True):
    """JSON booleans arrive as bools; tolerate string forms too."""
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no", "")
    return bool(value)


def _as_label_set(value):
    """Subject labels to leave out — accepts a JSON list or comma-separated string."""
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, (list, tuple, set)):
        return set()
    return {str(item).strip().lower() for item in value if str(item).strip()}


def _link_subject(unit, name):
    """The class's academics subject a hand-typed row refers to (best effort)."""
    from academics.models import Subject

    if not unit or not name:
        return None
    return (
        Subject.objects.filter(
            unit=unit, label__iexact=name.strip(), category="subject", is_active=True
        )
        .order_by("pk")
        .first()
    )


def _auto_subjects(unit, department, include_common=True, exclude_labels=None):
    """Class subjects a teacher-mode shell starts with (same scoping as the
    create form: department rows, optionally plus the common ones, deduped by
    label). ``exclude_labels`` are the subjects the admin chose to leave out
    of this particular exam."""
    from academics.models import Subject

    if unit is None:
        return []
    qs = (
        Subject.objects.filter(
            unit=unit,
            is_active=True,
            category="subject",
            status=Subject.FeeType.SUBJECT,
        )
        .select_related("department")
        .order_by("label")
    )
    if department is not None:
        if include_common:
            qs = qs.filter(Q(department=department) | Q(department__isnull=True))
        else:
            qs = qs.filter(department=department)
    skip = exclude_labels or set()
    seen = set()
    out = []
    for s in qs:
        key = (s.label or "").strip().lower()
        if not key or key in seen or key in skip:
            continue
        seen.add(key)
        out.append(s)
    return out


def subject_teachers(exam):
    """exam-subject pk -> assigned teachers (via the TeacherSubject mapping).

    Linked rows match on the academics subject FK; rows typed by hand fall
    back to name matching inside the exam's class.
    """
    subs = list(exam.subjects.all())
    out = {}
    linked = {s.pk: s.subject_id for s in subs if s.subject_id}
    if linked:
        by_subject = {}
        for r in (
            TeacherSubject.objects.filter(subject_id__in=set(linked.values()))
            .select_related("teacher")
            .order_by("teacher__name")
        ):
            by_subject.setdefault(r.subject_id, {})[r.teacher_id] = r.teacher
        for pk, subject_id in linked.items():
            out[pk] = list(by_subject.get(subject_id, {}).values())
    unlinked = [s for s in subs if not s.subject_id]
    if unlinked:
        by_label = {}
        for r in (
            TeacherSubject.objects.filter(subject__unit=exam.unit)
            .select_related("teacher", "subject")
            .order_by("teacher__name")
        ):
            label = (r.subject.label or "").strip().lower()
            by_label.setdefault(label, {})[r.teacher_id] = r.teacher
        for s in unlinked:
            out[s.pk] = list(by_label.get(s.name.strip().lower(), {}).values())
    return out


def subject_teachers_bulk(exams):
    """{exam pk: {exam-subject pk: [teachers]}} for a page of exams.

    Same ownership rules as ``subject_teachers`` (linked FK first, hand-typed
    rows by class + label), but two TeacherSubject queries cover every exam
    instead of one or two per exam.
    """
    exams = list(exams)
    if not exams:
        return {}
    subs_by_exam = {exam.pk: list(exam.subjects.all()) for exam in exams}
    linked_ids = {
        sub.subject_id
        for subs in subs_by_exam.values()
        for sub in subs
        if sub.subject_id
    }
    unlinked_units = {
        exam.unit_id
        for exam in exams
        if exam.unit_id
        and any(not sub.subject_id for sub in subs_by_exam.get(exam.pk, []))
    }
    by_subject = {}
    if linked_ids:
        for r in (
            TeacherSubject.objects.filter(subject_id__in=linked_ids)
            .select_related("teacher")
            .order_by("teacher__name")
        ):
            by_subject.setdefault(r.subject_id, {})[r.teacher_id] = r.teacher
    by_unit_label = {}
    if unlinked_units:
        for r in (
            TeacherSubject.objects.filter(subject__unit_id__in=unlinked_units)
            .select_related("teacher", "subject")
            .order_by("teacher__name")
        ):
            label = (r.subject.label or "").strip().lower()
            by_unit_label.setdefault((r.subject.unit_id, label), {})[
                r.teacher_id
            ] = r.teacher
    out = {}
    for exam in exams:
        owners = {}
        for sub in subs_by_exam.get(exam.pk, []):
            if sub.subject_id:
                owners[sub.pk] = list(by_subject.get(sub.subject_id, {}).values())
            else:
                owners[sub.pk] = list(
                    by_unit_label.get(
                        (exam.unit_id, sub.name.strip().lower()), {}
                    ).values()
                )
        out[exam.pk] = owners
    return out


def pending_subjects(exam):
    """Names of subject rows not configured yet (teacher-entry mode)."""
    return [s.name for s in exam.subjects.all() if float(s.full_marks or 0) <= 0]


def pending_message(names):
    return (
        "Subject setup is incomplete: "
        + ", ".join(names)
        + ". Assign teachers or fill the subjects from the exam page first."
    )


def _save_subject_config(exam, sub, payload):
    """Validate + save one subject row (shared by admin and teacher paths)."""
    if exam.status == Exam.Status.PUBLISHED:
        return None, "Published exams are locked. Unpublish first."
    merged = {
        "name": sub.name,
        "fullMarks": payload.get("fullMarks", sub.full_marks),
        "passMarks": payload.get("passMarks", sub.pass_marks),
        "cqFull": payload.get("cqFull", sub.cq_full),
        "cqPass": payload.get("cqPass", sub.cq_pass),
        "mcqFull": payload.get("mcqFull", sub.mcq_full),
        "mcqPass": payload.get("mcqPass", sub.mcq_pass),
        "passRule": payload.get("passRule", sub.pass_rule),
    }
    cleaned, err = _clean_subjects([merged])
    if err:
        return None, err
    for k, v in cleaned[0].items():
        setattr(sub, k, v)
    sub.save()
    _rollup(exam)
    return sub, None


def serialize_subject(s, owners=None):
    teachers = (owners or {}).get(s.pk, [])
    return {
        "id": str(s.pk),
        "name": s.name,
        "fullMarks": float(s.full_marks or 0),
        "passMarks": float(s.pass_marks or 0),
        "cqFull": float(s.cq_full or 0),
        "cqPass": float(s.cq_pass or 0),
        "mcqFull": float(s.mcq_full or 0),
        "mcqPass": float(s.mcq_pass or 0),
        "passRule": s.pass_rule,
        "hasSplit": s.has_split,
        # Teacher-entry support: ``configured`` false while a row waits for
        # its subject teacher; teacher* say who owns it right now.
        "configured": float(s.full_marks or 0) > 0,
        "subjectId": s.subject.public_id if s.subject_id else "",
        "teacherId": teachers[0].public_id if teachers else "",
        "teacherName": teachers[0].name if teachers else "",
        "teacherCount": len(teachers),
    }


def serialize_exam(exam, owners=None):
    if owners is None:
        owners = subject_teachers(exam)
    subjects = [serialize_subject(s, owners) for s in exam.subjects.all()]
    return {
        "id": str(exam.pk),
        "name": exam.name,
        "examDate": as_date_iso(exam.exam_date),
        "classId": exam.unit.public_id if exam.unit else "",
        "sectionId": exam.section.public_id if exam.section else None,
        "departmentId": exam.department.public_id if exam.department else None,
        "fullMarks": float(exam.full_marks or 0),
        "passMarks": float(exam.pass_marks or 0),
        "status": exam.status,
        "subjects": subjects,
    }


def subject_pass(subject, cq, mcq):
    """One subject pass/fail. Zero bars auto-pass (that part isn't examined)."""
    total = (cq or 0) + (mcq or 0)
    full = float(subject.full_marks or 0)
    if full <= 0:
        return True
    if not subject.has_split:
        return total >= float(subject.pass_marks or 0)
    if subject.pass_rule == ExamSubject.PassRule.COMBINE:
        return total >= float(subject.pass_marks or 0)
    # Separate: each examined part has its own pass bar; no extra total bar.
    cq_ok = float(subject.cq_full or 0) <= 0 or (cq or 0) >= float(subject.cq_pass or 0)
    mcq_ok = float(subject.mcq_full or 0) <= 0 or (mcq or 0) >= float(subject.mcq_pass or 0)
    return bool(cq_ok and mcq_ok)


def _clean_subjects(raw):
    """Validated subject list or an error message. Never half-saves."""
    if not isinstance(raw, list) or not raw:
        return None, "At least one subject is required."
    seen = set()
    out = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        try:
            full = float(item.get("fullMarks") or 0)
            passed = float(item.get("passMarks") or 0)
            cq_full = float(item.get("cqFull") or 0)
            cq_pass = float(item.get("cqPass") or 0)
            mcq_full = float(item.get("mcqFull") or 0)
            mcq_pass = float(item.get("mcqPass") or 0)
        except (TypeError, ValueError):
            return None, f"Marks must be numbers ({name})."
        if full <= 0:
            return None, f"Full marks must be above 0 ({name})."
        if not 0 <= passed <= full:
            return None, f"Pass marks must sit inside full marks ({name})."
        if cq_full + mcq_full > 0 and abs((cq_full + mcq_full) - full) > 0.001:
            return None, f"CQ + MCQ must equal full marks ({name})."
        for bar, top in ((cq_pass, cq_full), (mcq_pass, mcq_full)):
            if not 0 <= bar <= top:
                return None, f"CQ/MCQ pass must sit inside its part ({name})."
        rule = str(item.get("passRule") or "separate").strip().lower()
        if rule not in ("separate", "combine"):
            return None, f"Pass rule must be separate or combine ({name})."
        out.append({
            "name": name, "full_marks": full, "pass_marks": passed,
            "cq_full": cq_full, "cq_pass": cq_pass,
            "mcq_full": mcq_full, "mcq_pass": mcq_pass,
            "pass_rule": rule,
        })
    if not out:
        return None, "At least one subject is required."
    return out, None


def _rollup(exam):
    """Exam totals always equal their subjects — never hand-edited."""
    subs = list(exam.subjects.all())
    exam.full_marks = round(sum(float(s.full_marks or 0) for s in subs), 2)
    exam.pass_marks = round(sum(float(s.pass_marks or 0) for s in subs), 2)
    exam.save(update_fields=["full_marks", "pass_marks"])


class SchoolResultViewSet(EnvelopeMixin, ModelViewSet):
    queryset = (
        Exam.objects.select_related("unit", "section", "department")
        .prefetch_related(
            Prefetch(
                "subjects",
                queryset=ExamSubject.objects.select_related("subject"),
            )
        )
        .all()
    )
    pagination_class = EnvelopePagination
    lookup_field = "pk"
    permission_classes = [IsAdminOrSuperadmin, ModuleGatePermission]

    def get_queryset(self):
        from academics.models import Department, Section, Unit

        qs = self.queryset.all()
        params = alias_params(self.request.query_params)
        if params.get("search"):
            qs = qs.filter(name__icontains=params["search"])
        unit_id = params.get("unitId")
        if unit_id:
            unit = Unit.objects.filter(public_id=unit_id).first()
            qs = qs.filter(unit=unit) if unit else qs.none()
        section_id = params.get("sectionId") or params.get("batchId")
        if section_id:
            section = Section.objects.filter(public_id=section_id).first()
            qs = qs.filter(section=section) if section else qs.none()
        department_id = params.get("departmentId")
        if department_id:
            department = Department.objects.filter(public_id=department_id).first()
            qs = qs.filter(department=department) if department else qs.none()
        if params.get("status"):
            qs = qs.filter(status=params["status"])
        return qs.order_by("-exam_date", "-pk")

    def list(self, request, *args, **kwargs):
        qs = self.get_queryset()
        page = self.paginate_queryset(qs)
        if page is not None:
            rows = list(page)
            owners = subject_teachers_bulk(rows)
            return self.get_paginated_response(
                [serialize_exam(e, owners.get(e.pk)) for e in rows]
            )
        rows = list(qs)
        owners = subject_teachers_bulk(rows)
        return ok(
            [serialize_exam(e, owners.get(e.pk)) for e in rows],
            message="Exams fetched",
        )

    def retrieve(self, request, *args, **kwargs):
        return ok(serialize_exam(self.get_object()), message="Exam fetched")

    def create(self, request, *args, **kwargs):
        from academics.models import Department
        from core.school import resolve_unit_section

        payload = alias_params(request.data)
        name = str(payload.get("name") or "").strip()
        if not name:
            return error("Exam name is required.")
        unit, section, scope_error = resolve_unit_section(payload)
        if scope_error:
            return error(scope_error)
        department = None
        department_id = str(payload.get("departmentId") or "").strip()
        if department_id:
            department = Department.objects.filter(public_id=department_id).first()
            if not department:
                return error("Department not found.")
            if department.unit_id != unit.id:
                return error("Department does not belong to this class.")
        if exam_entry_mode() == SystemConfig.ExamEntryMode.TEACHER:
            # Shell-only create: every class subject becomes a pending row
            # (full_marks 0) that its assigned teacher fills in later. The
            # admin may leave subjects out of this exam while creating it.
            excluded = _as_label_set(payload.get("excludeSubjects"))
            auto_subjects = _auto_subjects(
                unit,
                department,
                include_common=_as_bool(payload.get("includeCommon")),
                exclude_labels=excluded,
            )
            subjects = [
                {
                    "name": s.label,
                    "full_marks": 0,
                    "pass_marks": 0,
                    "cq_full": 0,
                    "cq_pass": 0,
                    "mcq_full": 0,
                    "mcq_pass": 0,
                    "pass_rule": ExamSubject.PassRule.SEPARATE,
                    "subject": s,
                }
                for s in auto_subjects
            ]
            if not subjects:
                return error(
                    "Keep at least one subject in the exam."
                    if excluded
                    else "No subjects found for this class. Add them from Academics first."
                )
        else:
            subjects, err = _clean_subjects(payload.get("subjects"))
            if err:
                return error(err)
            for s in subjects:
                s["subject"] = _link_subject(unit, s["name"])
        exam = Exam.objects.create(
            name=name,
            exam_date=payload.get("examDate"),
            unit=unit,
            section=section,
            department=department,
            status=Exam.Status.DRAFT,
        )
        for s in subjects:
            ExamSubject.objects.create(exam=exam, **s)
        _rollup(exam)
        return ok(serialize_exam(exam), message="Exam created", status=201)

    def update(self, request, *args, **kwargs):
        exam = self.get_object()
        payload = alias_params(request.data) if isinstance(request.data, dict) else dict(request.data)
        if payload.get("status") and len(payload) == 1:
            status_value = str(payload["status"])
            valid = {value for value, _ in Exam.Status.choices}
            if status_value not in valid:
                return error("Invalid status.")
            if status_value in ("active", "published"):
                pending = pending_subjects(exam)
                if pending:
                    return error(pending_message(pending))
            exam.status = status_value
            exam.save(update_fields=["status"])
            message = "Result published" if status_value == "published" else "Exam updated"
            return ok(serialize_exam(exam), message=message)
        if exam.status == Exam.Status.PUBLISHED:
            return error("Published results cannot be changed. Unpublish first.")
        for key, attr in (("name", "name"), ("examDate", "exam_date")):
            if key in payload and payload[key] not in (None, ""):
                setattr(exam, attr, payload[key])
        if "status" in payload:
            exam.status = payload["status"]
        # Teacher-entry: an exam cannot go live while any subject still waits
        # for its teacher (rows with full_marks 0). A payload that replaces the
        # subjects list outright is always fully configured, so only guard the
        # path that keeps the existing rows.
        new_status = str(payload.get("status") or exam.status)
        if new_status in ("active", "published") and "subjects" not in payload:
            pending = pending_subjects(exam)
            if pending:
                return error(pending_message(pending))
        if "subjects" in payload:
            subjects, err = _clean_subjects(payload.get("subjects"))
            if err:
                return error(err)
            # Match by name so existing marks survive a rename-free edit;
            # only truly removed subjects (and their marks) go away.
            wanted = {s["name"].lower(): s for s in subjects}
            for old in list(exam.subjects.all()):
                if old.name.lower() not in wanted:
                    old.delete()
                else:
                    row = wanted.pop(old.name.lower())
                    if old.subject_id is None:
                        row["subject"] = _link_subject(exam.unit, row["name"])
                    for k, v in row.items():
                        setattr(old, k, v)
                    old.save()
            for s in wanted.values():
                s["subject"] = _link_subject(exam.unit, s["name"])
                ExamSubject.objects.create(exam=exam, **s)
        exam.save()
        _rollup(exam)
        return ok(serialize_exam(exam), message="Exam updated")

    def destroy(self, request, *args, **kwargs):
        self.get_object().delete()
        return ok(None, message="Exam removed")

    @action(detail=True, methods=["patch", "put", "delete"], url_path=r"subjects/(?P<subject_id>\d+)")
    def patch_subject(self, request, pk=None, subject_id=None):
        """Admin: fill/replace or remove one subject row in place.

        Teacher-entry mode blocks publish until every row carries numbers;
        the admin can fill the rows whose teacher is missing right from the
        exam page. Doubles as the classic-mode per-row edit. DELETE drops the
        subject (and its marks) while the exam is still editable.
        """
        exam = self.get_object()
        sub = exam.subjects.filter(pk=subject_id).first()
        if sub is None:
            return error("Subject not found.", status=404)
        if request.method == "DELETE":
            if exam.status == Exam.Status.PUBLISHED:
                return error("Published exams are locked. Unpublish first.")
            if exam.subjects.count() <= 1:
                return error("An exam needs at least one subject.")
            name = sub.name
            sub.delete()
            _rollup(exam)
            return ok(serialize_exam(exam), message=f"{name} removed from the exam")
        payload = alias_params(request.data) if isinstance(request.data, dict) else {}
        sub, err = _save_subject_config(exam, sub, payload)
        if err:
            return error(err)
        return ok(serialize_subject(sub), message="Subject saved")

    @action(detail=True, methods=["get", "post"], url_path="entries")
    def entries(self, request, pk=None):
        exam = self.get_object()
        if request.method == "GET":
            roster = Student.objects.filter(unit=exam.unit)
            if exam.section is not None:
                roster = roster.filter(section=exam.section)
            if exam.department is not None:
                roster = roster.filter(department=exam.department)
            roster = order_by_roll(roster, after=["name"])
            subjects = list(exam.subjects.all())
            by_student = {}
            for m in exam.entries.select_related("student", "subject"):
                by_student.setdefault(m.student_id, {})[m.subject_id] = m
            rows = []
            for s in roster:
                marks = by_student.get(s.pk, {})
                rows.append({
                    "studentId": str(s.pk),
                    "studentName": s.name,
                    "roll": s.roll,
                    "photoUrl": photo_url(getattr(s, "photo", "") or ""),
                    "gender": getattr(s, "gender", "") or "",
                    "subjects": [
                        {
                            "subjectId": str(sub.pk),
                            "name": sub.name,
                            "cq": float((marks.get(sub.pk).cq_marks if marks.get(sub.pk) else 0) or 0),
                            "mcq": float((marks.get(sub.pk).mcq_marks if marks.get(sub.pk) else 0) or 0),
                            "total": float((marks.get(sub.pk).marks_obtained if marks.get(sub.pk) else 0) or 0),
                            "absent": bool(marks.get(sub.pk).absent) if marks.get(sub.pk) else False,
                            "entered": sub.pk in marks,
                        }
                        for sub in subjects
                    ],
                })
            return ok(rows, message="Results fetched")
        if exam.status == Exam.Status.PUBLISHED:
            return error("Published results cannot be changed. Unpublish first.")
        rows = (request.data or {}).get("entries") if isinstance(request.data, dict) else None
        if rows is None:
            rows = []
        if not isinstance(rows, list):
            return error("Expected a list of result entries.")
        subjects = {s.pk: s for s in exam.subjects.all()}
        by_name = {s.name.lower(): s for s in subjects.values()}
        # Batch student lookup: one query for every row instead of Student.find
        # per row.
        row_dicts = [row for row in rows if isinstance(row, dict)]
        student_ids = student_pks(
            [row.get("studentId", "") for row in row_dicts]
        )
        students_by_id = {
            s.pk: s for s in Student.objects.filter(pk__in=student_ids).only("pk", "name")
        }
        errors = []
        pending = {}
        count = 0

        def reject(row_number, student_id, subject_id, message):
            errors.append(
                {
                    "row": row_number,
                    "studentId": str(student_id or ""),
                    "subjectId": str(subject_id or ""),
                    "message": message,
                }
            )

        for row_index, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                reject(row_index, "", "", "Each entry must be an object.")
                continue
            raw_student_id = str(row.get("studentId", "") or "").strip()
            student = None
            if raw_student_id.isdigit():
                try:
                    student = students_by_id.get(int(raw_student_id))
                except ValueError:
                    student = None
            if not student:
                reject(
                    row_index,
                    raw_student_id,
                    "",
                    "Student not found.",
                )
                continue
            marks = row.get("marks") or []
            if not isinstance(marks, list):
                reject(
                    row_index,
                    raw_student_id,
                    "",
                    "Marks must be a list.",
                )
                continue
            for m in marks:
                if not isinstance(m, dict):
                    reject(
                        row_index,
                        raw_student_id,
                        "",
                        "Each mark must be an object.",
                    )
                    continue
                subject_token = m.get("subjectId")
                sub = (
                    subjects.get(int(subject_token))
                    if str(subject_token or "").strip().isascii()
                    and str(subject_token or "").strip().isdigit()
                    else None
                )
                if sub is None:
                    sub = by_name.get(str(m.get("name") or "").strip().lower())
                if sub is None:
                    reject(
                        row_index,
                        raw_student_id,
                        subject_token or m.get("name") or "",
                        "Subject not found.",
                    )
                    continue
                absent = bool(m.get("absent"))
                try:
                    cq = 0.0 if absent else float(m.get("cq") or m.get("cqMarks") or 0)
                    mcq = 0.0 if absent else float(m.get("mcq") or m.get("mcqMarks") or 0)
                    if "total" in m and not (
                        m.get("cq")
                        or m.get("mcq")
                        or m.get("cqMarks")
                        or m.get("mcqMarks")
                    ):
                        total = float(m.get("total") or 0)
                        cq, mcq = total, 0.0
                    else:
                        total = cq + mcq
                except (TypeError, ValueError):
                    reject(
                        row_index,
                        raw_student_id,
                        sub.pk,
                        "Marks must be numbers.",
                    )
                    continue
                top = float(sub.cq_full or 0) + float(sub.mcq_full or 0) or float(
                    sub.full_marks or 0
                )
                if not 0 <= cq <= float(sub.cq_full or top):
                    reject(
                        row_index,
                        raw_student_id,
                        sub.pk,
                        "CQ marks are out of range.",
                    )
                    continue
                if not 0 <= mcq <= float(sub.mcq_full or top):
                    reject(
                        row_index,
                        raw_student_id,
                        sub.pk,
                        "MCQ marks are out of range.",
                    )
                    continue
                if total > float(sub.full_marks or 0):
                    reject(
                        row_index,
                        raw_student_id,
                        sub.pk,
                        "Total is above full marks.",
                    )
                    continue
                # Keep the last row for a student/subject pair, matching the
                # old sequential update_or_create behavior.
                pending[(student.pk, sub.pk)] = (
                    student,
                    sub,
                    {
                        "student_name": student.name,
                        "subject_name": sub.name,
                        "cq_marks": cq,
                        "mcq_marks": mcq,
                        "marks_obtained": total,
                        "absent": absent,
                    },
                )
                count += 1

        if pending:
            with transaction.atomic():
                existing = {
                    (entry.student_id, entry.subject_id): entry
                    for entry in ResultEntry.objects.filter(
                        exam=exam,
                        subject_id__in={sub.pk for _s, sub, _v in pending.values()},
                        student_id__in={student.pk for student, _s, _v in pending.values()},
                    )
                }
                to_create = []
                to_update = []
                for (student_id, subject_id), (student, sub, values) in pending.items():
                    entry = existing.get((student_id, subject_id))
                    if entry is None:
                        to_create.append(
                            ResultEntry(
                                exam=exam,
                                student=student,
                                subject=sub,
                                **values,
                            )
                        )
                    else:
                        for field, value in values.items():
                            setattr(entry, field, value)
                        entry.updated_at = timezone.now()
                        to_update.append(entry)
                if to_create:
                    ResultEntry.objects.bulk_create(to_create, batch_size=500)
                if to_update:
                    ResultEntry.objects.bulk_update(
                        to_update,
                        [
                            "student_name",
                            "subject_name",
                            "cq_marks",
                            "mcq_marks",
                            "marks_obtained",
                            "absent",
                            "updated_at",
                        ],
                        batch_size=500,
                    )
        message = f"{count} marks saved"
        if errors:
            message += f", {len(errors)} rejected"
        return ok({"saved": count, "errors": errors}, message=message)

    @action(detail=True, methods=["get"], url_path="results")
    def results(self, request, pk=None):
        """Computed report: per-subject pass/grade + total + rank + summary."""
        exam = self.get_object()
        subjects = list(exam.subjects.all())
        full_total = sum(float(s.full_marks or 0) for s in subjects)
        by_student = {}
        for m in exam.entries.select_related("student", "subject"):
            by_student.setdefault(m.student_id, {"name": m.student_name, "marks": {}})[ "marks"][m.subject_id] = m
        roster = Student.objects.filter(unit=exam.unit)
        if exam.section is not None:
            roster = roster.filter(section=exam.section)
        if exam.department is not None:
            roster = roster.filter(department=exam.department)
        names = {s.pk: s.name for s in roster}
        rolls = {s.pk: s.roll for s in roster}
        photos = {s.pk: photo_url(getattr(s, "photo", "") or "") for s in roster}
        genders = {s.pk: getattr(s, "gender", "") or "" for s in roster}
        rows = []
        for sid, pack in by_student.items():
            sub_rows = []
            all_pass = True
            total = 0.0
            for sub in subjects:
                m = pack["marks"].get(sub.pk)
                cq = float(m.cq_marks or 0) if m else 0.0
                mcq = float(m.mcq_marks or 0) if m else 0.0
                tot = float(m.marks_obtained or 0) if m else 0.0
                absent = bool(m.absent) if m else False
                passed = False if absent else subject_pass(sub, cq, mcq)
                all_pass = all_pass and passed
                total += tot
                sub_rows.append({
                    "subjectId": str(sub.pk), "name": sub.name,
                    "cq": cq, "mcq": mcq, "total": tot,
                    "full": float(sub.full_marks or 0),
                    "passed": passed, "absent": absent,
                    "grade": "F" if absent else grade_from_marks(tot, float(sub.full_marks or 0)),
                })
            has_any = any(pack["marks"].get(s.pk) is not None for s in subjects)
            passed_all = bool(subjects) and has_any and all_pass
            rows.append({
                "studentId": str(sid),
                "studentName": pack["name"] or names.get(sid, ""),
                "roll": rolls.get(sid),
                "photoUrl": photos.get(sid, ""),
                "gender": genders.get(sid, ""),
                "subjects": sub_rows,
                "total": total,
                "percentage": round((total / full_total) * 100, 2) if full_total else 0,
                "grade": "F" if not passed_all else grade_from_marks(total, full_total),
                "passed": passed_all,
            })
        # Merit niyom: age sob pass kora student total onujayi, tarpor fail kora student total onujayi.
        # Fail korle jotoi number pak, pass kora student er upore rank jabe na.
        rows.sort(key=lambda r: (not r["passed"], -r["total"]))
        rank = 0
        prev = None
        for i, r in enumerate(rows):
            key = (r["passed"], r["total"])
            if prev is None or key != prev:
                rank = i + 1
                prev = key
            r["rank"] = rank
        passed_n = sum(1 for r in rows if r["passed"])
        return ok({
            "subjects": [serialize_subject(s) for s in subjects],
            "fullMarks": full_total,
            "rows": rows,
            "summary": {
                "students": len(rows),
                "passed": passed_n,
                "failed": len(rows) - passed_n,
                "passRate": round((passed_n / len(rows)) * 100, 2) if rows else 0,
            },
        }, message="Results computed")


class ParentResultsView(EnvelopeMixin, ModelViewSet):
    http_method_names = ["get"]

    def list(self, request, *args, **kwargs):
        from core.frontend_views import my_students

        student_id = str(request.query_params.get("studentId") or "")
        student = Student.find(student_id)
        if not student:
            return error("Student not found.", status=404)
        user = getattr(request, "user", None)
        role = getattr(user, "role", "") if user is not None else ""
        if role == "parent":
            allowed = {s.pk for s in my_students(user)}
            if student.pk not in allowed:
                return error("Not your child.", status=403)
        elif role not in MANAGEMENT_ROLES:
            # Staff read for oversight: management only — teachers have their
            # own exam screens for every student they need.
            return error(
                "This is available to parents and management staff only.",
                status=403,
            )
        rows = []
        for entry in (
            ResultEntry.objects.filter(student=student, exam__status=Exam.Status.PUBLISHED)
            .select_related("exam", "subject")
            .order_by("-exam__exam_date")
        ):
            exam = entry.exam
            sub = entry.subject
            if sub is None:
                continue
            cq = float(entry.cq_marks or 0)
            mcq = float(entry.mcq_marks or 0)
            tot = float(entry.marks_obtained or 0)
            passed = False if entry.absent else subject_pass(sub, cq, mcq)
            rows.append(
                {
                    "examId": str(exam.pk),
                    "examName": exam.name,
                    "examDate": as_date_iso(exam.exam_date),
                    "subjectId": str(sub.pk),
                    "subjectName": sub.name,
                    "fullMarks": float(sub.full_marks or 0),
                    "passMarks": float(sub.pass_marks or 0),
                    "published": True,
                    "cq": cq,
                    "mcq": mcq,
                    "marksObtained": tot,
                    "absent": bool(entry.absent),
                    "passed": passed,
                    "grade": "F" if entry.absent else grade_from_marks(tot, float(sub.full_marks or 0)),
                }
            )
        return ok(rows, message="Student results fetched")
