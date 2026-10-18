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

from rest_framework.viewsets import ModelViewSet

from core.api import EnvelopeMixin, as_date_iso, ok
from core.models import SystemConfig
from core.school import alias_params, error
from students.models import Student

from .models import Exam, ResultEntry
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


def owned_subjects(teacher, exam):
    """The exam-subject rows this teacher may read/write.

    Linked rows match on the academics subject FK; rows typed by hand fall
    back to name matching against the teacher's class mappings.
    """
    from staff.models import TeacherSubject

    mine = set(
        TeacherSubject.objects.filter(teacher=teacher).values_list(
            "subject_id", flat=True
        )
    )
    labels = {
        (label or "").strip().lower()
        for label in TeacherSubject.objects.filter(
            teacher=teacher, subject__unit=exam.unit
        ).values_list("subject__label", flat=True)
    }
    labels.discard("")
    out = []
    for sub in exam.subjects.all():
        if sub.subject_id:
            if sub.subject_id in mine:
                out.append(sub)
        elif sub.name.strip().lower() in labels:
            out.append(sub)
    return out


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

    queryset = Exam.objects.select_related("unit", "section", "department").all()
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
        rows = []
        for exam in self.queryset.all():
            subs = owned_subjects(teacher, exam)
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
                "marks": {
                    str(sub.pk): _mark_pack(marks_by_sub.get(sub.pk, {}).get(s.pk))
                    for sub in subs
                },
            }
            for s in roster.order_by("roll", "name")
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
        cleaned = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            student = Student.find(row.get("studentId", ""))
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
        for student, cq, mcq, total, absent in cleaned:
            ResultEntry.objects.update_or_create(
                exam=exam,
                student=student,
                subject=sub,
                defaults={
                    "student_name": student.name,
                    "subject_name": sub.name,
                    "cq_marks": cq,
                    "mcq_marks": mcq,
                    "marks_obtained": total,
                    "absent": absent,
                },
            )
        return ok({"saved": len(cleaned)}, message=f"{len(cleaned)} marks saved")
