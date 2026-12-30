"""Teacher-panel exam endpoints (teacher-entry modes).

Reachable while the institute-wide switch is ``teacher`` or ``marks``
(super-admin sets it). In ``teacher`` mode the admin creates only the exam
shell and each subject's assigned teacher fills their own row — category +
CQ/MCQ full/pass bars + pass rule — and then enters the student marks for it.
In ``marks`` mode the admin keeps the subject setup and teachers only enter
the student marks for their own subjects. Everything is scoped to the
teacher's own TeacherSubject mappings, so one teacher can never touch
another's subject. Admin-side exam routes live in ``school_views``.
"""

from django.db import transaction
from django.db.models import Count, Prefetch
from django.utils import timezone
from rest_framework.viewsets import ModelViewSet

from core.api import EnvelopeMixin, as_date_iso, ok
from core.models import SystemConfig
from core.photos import photo_url
from core.school import alias_params, error
from students.models import Student, student_pks
from students.rolls import order_by_roll

from .models import Exam, ExamSubject, ResultEntry
from .school_views import _save_subject_config, exam_entry_mode, serialize_subject


def my_teacher(request):
    """The Teacher row linked to this login (None when unlinked)."""
    from staff.models import Teacher

    user = getattr(request, "user", None)
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    profile = getattr(user, "profile", None)
    if profile is not None and isinstance(profile, Teacher):
        return profile
    return Teacher.objects.filter(user=user).first()


def _ownership_index(teacher):
    """One teacher's subject ownership in two cheap lookups.

    Returns ``(subject ids, {unit id: labels})``. ``owned_subjects`` and the
    work summary both need this; keeping it out of the per-exam loop means a
    list of N exams costs one query instead of 2N.
    """
    from staff.models import TeacherSubject

    mine = set()
    labels_by_unit = {}
    rows = TeacherSubject.objects.filter(teacher=teacher).values_list(
        "subject_id", "subject__label", "subject__unit_id"
    )
    for subject_id, label, unit_id in rows:
        if subject_id:
            mine.add(subject_id)
        label = (label or "").strip().lower()
        if label:
            labels_by_unit.setdefault(unit_id, set()).add(label)
    return mine, labels_by_unit


def _owned_from_index(exam, mine, labels_by_unit):
    """The exam-subject rows this teacher owns (see ``owned_subjects``)."""
    labels = labels_by_unit.get(exam.unit_id, set())
    out = []
    for sub in exam.subjects.all():
        if sub.subject_id:
            if sub.subject_id in mine:
                out.append(sub)
        elif sub.name.strip().lower() in labels:
            out.append(sub)
    return out


def owned_subjects(teacher, exam):
    """The exam-subject rows this teacher may read/write.

    Linked rows match on the academics subject FK; rows typed by hand fall
    back to name matching against the teacher's class mappings.
    """
    mine, labels_by_unit = _ownership_index(teacher)
    return _owned_from_index(exam, mine, labels_by_unit)


def _roster_buckets(exams):
    """(unit, section, department) -> student count, for every exam's class."""
    unit_ids = {e.unit_id for e in exams if e.unit_id}
    if not unit_ids:
        return {}
    rows = (
        Student.objects.filter(unit_id__in=unit_ids)
        .values("unit_id", "section_id", "department_id")
        .annotate(total=Count("pk"))
    )
    return {
        (r["unit_id"], r["section_id"], r["department_id"]): r["total"] for r in rows
    }


def _roster_size(exam, buckets):
    """Students the exam covers — same filters as ``retrieve``'s roster."""
    if not exam.unit_id:
        return 0
    total = 0
    for (unit_id, section_id, dept_id), count in buckets.items():
        if unit_id != exam.unit_id:
            continue
        if exam.section_id and section_id != exam.section_id:
            continue
        if exam.department_id and dept_id != exam.department_id:
            continue
        total += count
    return total


def _entered_counts(exam_ids):
    """(exam id, subject id) -> students with a saved mark, one query."""
    rows = (
        ResultEntry.objects.filter(exam_id__in=exam_ids, subject__isnull=False)
        .values("exam_id", "subject_id")
        .annotate(total=Count("student_id", distinct=True))
    )
    return {(r["exam_id"], r["subject_id"]): r["total"] for r in rows}


def _mark_pack(m):
    if m is None:
        return {"cq": 0, "mcq": 0, "total": 0, "absent": False, "entered": False}
    return {
        "cq": float(m.cq_marks or 0),
        "mcq": float(m.mcq_marks or 0),
        "total": float(m.marks_obtained or 0),
        "absent": bool(m.absent),
        "entered": True,
    }


class TeacherExamViewSet(EnvelopeMixin, ModelViewSet):
    """Own-subject config + marks entry for the teacher panel."""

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
    lookup_field = "pk"

    def _gate(self, request):
        """(teacher, mode, error_response) — error_response set means denied."""
        mode = exam_entry_mode()
        if mode == SystemConfig.ExamEntryMode.ADMIN:
            return None, mode, error("Teacher exam entry is off for this institute.", status=403)
        teacher = my_teacher(request)
        if teacher is None:
            return None, mode, error(
                "No teacher/staff profile is linked to this login. Ask the admin to link one from Users.",
                status=404,
            )
        return teacher, mode, None

    def list(self, request, *args, **kwargs):
        teacher, mode, denied = self._gate(request)
        if denied:
            return denied
        can_config = mode == SystemConfig.ExamEntryMode.TEACHER
        mine, labels_by_unit = _ownership_index(teacher)
        rows = []
        for exam in self.queryset.all():
            subs = _owned_from_index(exam, mine, labels_by_unit)
            if not subs:
                continue
            rows.append(
                {
                    "id": str(exam.pk),
                    "name": exam.name,
                    "examDate": as_date_iso(exam.exam_date),
                    "classId": exam.unit.public_id if exam.unit else "",
                    "sectionId": exam.section.public_id if exam.section else None,
                    "status": exam.status,
                    "canConfig": can_config,
                    "subjects": [serialize_subject(s) for s in subs],
                }
            )
        return ok(rows, message="My exams fetched")

    def summary(self, request, *args, **kwargs):
        """Pending work for the sidebar badge + teacher dashboard card.

        Counts only *this* teacher's subjects and only exams still editable
        (published results are locked, so they are not work). Two kinds:
        ``setup`` rows (no numbers yet, teacher-entry mode) and ``marks``
        rows (students on the roster without a saved mark). A subject with
        no students is not work — there is nobody to mark.
        """
        teacher, mode, denied = self._gate(request)
        if denied:
            return denied
        can_config = mode == SystemConfig.ExamEntryMode.TEACHER
        exams = [
            exam
            for exam in self.queryset.all()
            if exam.status != Exam.Status.PUBLISHED
        ]
        mine, labels_by_unit = _ownership_index(teacher)
        owned = {exam.pk: _owned_from_index(exam, mine, labels_by_unit) for exam in exams}
        exams = [exam for exam in exams if owned[exam.pk]]

        buckets = _roster_buckets(exams)
        entered = _entered_counts([exam.pk for exam in exams])

        setup_subjects = setup_exams = marks_subjects = marks_exams = 0
        items = []
        for exam in exams:
            roster = _roster_size(exam, buckets)
            setup_names = []
            marks_count = 0
            for sub in owned[exam.pk]:
                if float(sub.full_marks or 0) <= 0:
                    # Only the teacher can fill a shell row; in marks-only
                    # mode this is the admin's job, so it is not their work.
                    if can_config:
                        setup_names.append(sub.name)
                    continue
                if roster > 0 and entered.get((exam.pk, sub.pk), 0) < roster:
                    marks_count += 1
            if not setup_names and not marks_count:
                continue
            setup_subjects += len(setup_names)
            marks_subjects += marks_count
            if setup_names:
                setup_exams += 1
            if marks_count:
                marks_exams += 1
            items.append(
                {
                    "examId": str(exam.pk),
                    "examName": exam.name,
                    "examDate": as_date_iso(exam.exam_date),
                    "setupSubjects": len(setup_names),
                    "setupSubjectNames": setup_names,
                    "marksSubjects": marks_count,
                }
            )

        # Soonest exam first — that is the one that blocks a publish.
        items.sort(key=lambda item: (item["examDate"], item["examName"]))
        return ok(
            {
                "setupSubjects": setup_subjects,
                "setupExams": setup_exams,
                "marksSubjects": marks_subjects,
                "marksExams": marks_exams,
                "pending": setup_subjects + marks_subjects,
                "items": items,
            },
            message="Exam work summary fetched",
        )

    def retrieve(self, request, *args, **kwargs):
        teacher, mode, denied = self._gate(request)
        if denied:
            return denied
        exam = self.get_object()
        subs = owned_subjects(teacher, exam)
        if not subs:
            return error("This exam has no subjects assigned to you.", status=403)
        roster = Student.objects.filter(unit=exam.unit)
        if exam.section is not None:
            roster = roster.filter(section=exam.section)
        if exam.department is not None:
            roster = roster.filter(department=exam.department)
        marks_by_sub = {}
        for m in ResultEntry.objects.filter(exam=exam, subject__in=subs):
            marks_by_sub.setdefault(m.subject_id, {})[m.student_id] = m
        students = [
            {
                "studentId": str(s.pk),
                "studentName": s.name,
                "roll": s.roll,
                "photoUrl": photo_url(getattr(s, "photo", "") or ""),
                "gender": getattr(s, "gender", "") or "",
                "marks": {
                    str(sub.pk): _mark_pack(marks_by_sub.get(sub.pk, {}).get(s.pk))
                    for sub in subs
                },
            }
            for s in order_by_roll(roster, after=["name"])
        ]
        return ok(
            {
                "id": str(exam.pk),
                "name": exam.name,
                "examDate": as_date_iso(exam.exam_date),
                "classId": exam.unit.public_id if exam.unit else "",
                "sectionId": exam.section.public_id if exam.section else None,
                "status": exam.status,
                "canConfig": mode == SystemConfig.ExamEntryMode.TEACHER,
                "subjects": [serialize_subject(s) for s in subs],
                "students": students,
            },
            message="My exam fetched",
        )

    def patch_subject(self, request, pk=None, subject_id=None):
        """Fill (or re-fill) one of the teacher's own subject rows."""
        teacher, mode, denied = self._gate(request)
        if denied:
            return denied
        if mode != SystemConfig.ExamEntryMode.TEACHER:
            return error("Only the admin sets up subject numbers in this mode.", status=403)
        exam = self.get_object()
        sub = next(
            (s for s in owned_subjects(teacher, exam) if str(s.pk) == str(subject_id)),
            None,
        )
        if sub is None:
            return error("This subject is not assigned to you.", status=403)
        payload = alias_params(request.data) if isinstance(request.data, dict) else {}
        sub, err = _save_subject_config(exam, sub, payload)
        if err:
            return error(err)
        return ok(serialize_subject(sub), message="Subject saved")

    def save_marks(self, request, pk=None):
        """Student marks for one of the teacher's own subjects."""
        teacher, mode, denied = self._gate(request)
        if denied:
            return denied
        exam = self.get_object()
        if exam.status == Exam.Status.PUBLISHED:
            return error("Published results are locked. Ask the admin to unpublish first.")
        payload = request.data if isinstance(request.data, dict) else {}
        sub = next(
            (
                s
                for s in owned_subjects(teacher, exam)
                if str(s.pk) == str(payload.get("subjectId") or "")
            ),
            None,
        )
        if sub is None:
            return error("This subject is not assigned to you.", status=403)
        if float(sub.full_marks or 0) <= 0:
            if mode == SystemConfig.ExamEntryMode.MARKS:
                return error("The admin has not set up this subject's numbers yet.")
            return error("Fill this subject's marks bars before entering student marks.")
        rows = payload.get("marks")
        if not isinstance(rows, list):
            return error("Expected a list of marks.")
        top = float(sub.cq_full or 0) + float(sub.mcq_full or 0) or float(
            sub.full_marks or 0
        )
        # One query for every referenced student instead of Student.find()
        # per mark row, then validate the whole payload before writing.
        row_dicts = [row for row in rows if isinstance(row, dict)]
        ids = student_pks([row.get("studentId", "") for row in row_dicts])
        students_by_id = {
            s.pk: s for s in Student.objects.filter(pk__in=ids).only("pk", "name")
        }
        cleaned = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            raw_id = str(row.get("studentId", "") or "").strip()
            student = None
            if raw_id.isdigit():
                try:
                    student = students_by_id.get(int(raw_id))
                except ValueError:
                    student = None
            if not student:
                continue
            absent = bool(row.get("absent"))
            try:
                cq = 0.0 if absent else float(row.get("cq") or 0)
                mcq = 0.0 if absent else float(row.get("mcq") or 0)
                if "total" in row and not (row.get("cq") or row.get("mcq")):
                    total = 0.0 if absent else float(row.get("total") or 0)
                    cq, mcq = total, 0.0
                else:
                    total = cq + mcq
            except (TypeError, ValueError):
                return error(f"Marks must be numbers ({student.name}).")
            if not 0 <= cq <= float(sub.cq_full or top):
                return error(f"CQ marks are out of range ({student.name}).")
            if not 0 <= mcq <= float(sub.mcq_full or top):
                return error(f"MCQ marks are out of range ({student.name}).")
            if total > float(sub.full_marks or 0) + 0.001:
                return error(f"Total is above full marks ({student.name}).")
            cleaned.append((student, cq, mcq, total, absent))
        if cleaned:
            # Later rows for the same student win, matching the old sequential
            # update_or_create loop, while writes collapse into two statements.
            latest = {}
            for student, cq, mcq, total, absent in cleaned:
                latest[student.pk] = (student, cq, mcq, total, absent)
            with transaction.atomic():
                existing = {
                    entry.student_id: entry
                    for entry in ResultEntry.objects.filter(
                        exam=exam,
                        subject=sub,
                        student_id__in=list(latest),
                    )
                }
                to_create = []
                to_update = []
                for sid, (student, cq, mcq, total, absent) in latest.items():
                    values = {
                        "student_name": student.name,
                        "subject_name": sub.name,
                        "cq_marks": cq,
                        "mcq_marks": mcq,
                        "marks_obtained": total,
                        "absent": absent,
                    }
                    entry = existing.get(sid)
                    if entry is None:
                        to_create.append(
                            ResultEntry(
                                exam=exam, student=student, subject=sub, **values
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
        return ok({"saved": len(cleaned)}, message=f"{len(cleaned)} marks saved")
