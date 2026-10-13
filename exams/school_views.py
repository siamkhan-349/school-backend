"""School exams + results API (bare routes, envelope-wrapped).

Simple shape the Vue frontend reads — name/date/class/section/totals/status —
with none of the coaching template/OMR machinery. Lives beside the coaching
``ResultViewSet`` so old data keeps working while the school UI uses this.
"""

from rest_framework.decorators import action
from rest_framework.viewsets import ModelViewSet

from core.api import EnvelopeMixin, EnvelopePagination, as_date_iso, ok
from core.school import alias_params, error, grade_from_marks
from students.models import Student

from .models import SchoolExam, SchoolResultEntry


def serialize_exam(exam):
    return {
        "id": str(exam.pk),
        "name": exam.name,
        "examDate": as_date_iso(exam.exam_date),
        "classId": exam.unit.public_id if exam.unit else "",
        "sectionId": exam.batch.public_id if exam.batch else None,
        "fullMarks": float(exam.full_marks or 0),
        "passMarks": float(exam.pass_marks or 0),
        "status": exam.status,
    }


def serialize_entry(exam, student, saved=None):
    marks = float(saved.marks_obtained) if saved else 0
    return {
        "id": str(saved.pk) if saved else f"new_{student.pk}",
        "examId": str(exam.pk),
        "studentId": str(student.pk),
        "studentName": saved.student_name if saved and saved.student_name else student.name,
        "marksObtained": marks,
        "grade": grade_from_marks(marks, float(exam.full_marks or 0)),
        "entered": saved is not None,
    }


class SchoolResultViewSet(EnvelopeMixin, ModelViewSet):
    queryset = SchoolExam.objects.select_related("unit", "batch").all()
    pagination_class = EnvelopePagination
    lookup_field = "pk"

    def get_queryset(self):
        from academics.models import Batch, Unit

        qs = self.queryset.all()
        params = alias_params(self.request.query_params)
        if params.get("search"):
            qs = qs.filter(name__icontains=params["search"])
        unit_id = params.get("unitId")
        if unit_id:
            unit = Unit.objects.filter(public_id=unit_id).first()
            qs = qs.filter(unit=unit) if unit else qs.none()
        batch_id = params.get("batchId")
        if batch_id:
            batch = Batch.objects.filter(public_id=batch_id).first()
            qs = qs.filter(batch=batch) if batch else qs.none()
        if params.get("status"):
            qs = qs.filter(status=params["status"])
        return qs.order_by("-exam_date", "-pk")

    def list(self, request, *args, **kwargs):
        qs = self.get_queryset()
        page = self.paginate_queryset(qs)
        if page is not None:
            return self.get_paginated_response([serialize_exam(e) for e in page])
        return ok([serialize_exam(e) for e in qs], message="Exams fetched")

    def retrieve(self, request, *args, **kwargs):
        return ok(serialize_exam(self.get_object()), message="Exam fetched")

    def create(self, request, *args, **kwargs):
        from core.school import resolve_unit_batch

        payload = alias_params(request.data)
        name = str(payload.get("name") or "").strip()
        if not name:
            return error("Exam name is required.")
        unit, batch, scope_error = resolve_unit_batch(payload)
        if scope_error:
            return error(scope_error)
        try:
            full_marks = float(payload.get("fullMarks") or 100)
            pass_marks = float(payload.get("passMarks") or 33)
        except (TypeError, ValueError):
            return error("Marks must be numbers.")
        exam = SchoolExam.objects.create(
            name=name,
            exam_date=payload.get("examDate"),
            unit=unit,
            batch=batch,
            full_marks=full_marks,
            pass_marks=pass_marks,
            status=SchoolExam.Status.DRAFT,
        )
        return ok(serialize_exam(exam), message="Exam created", status=201)

    def update(self, request, *args, **kwargs):
        exam = self.get_object()
        payload = alias_params(request.data) if isinstance(request.data, dict) else dict(request.data)
        if payload.get("status") and len(payload) == 1:
            status_value = str(payload["status"])
            valid = {value for value, _ in SchoolExam.Status.choices}
            if status_value not in valid:
                return error("Invalid status.")
            exam.status = status_value
            exam.save(update_fields=["status"])
            message = "Result published" if status_value == "published" else "Exam updated"
            return ok(serialize_exam(exam), message=message)
        for key, attr in (("name", "name"), ("examDate", "exam_date"),
                          ("fullMarks", "full_marks"), ("passMarks", "pass_marks")):
            if key in payload and payload[key] not in (None, ""):
                setattr(exam, attr, payload[key])
        if "status" in payload:
            exam.status = payload["status"]
        exam.save()
        return ok(serialize_exam(exam), message="Exam updated")

    def destroy(self, request, *args, **kwargs):
        self.get_object().delete()
        return ok(None, message="Exam removed")

    @action(detail=True, methods=["get", "post"], url_path="entries")
    def entries(self, request, pk=None):
        exam = self.get_object()
        if request.method == "GET":
            roster = Student.objects.filter(unit=exam.unit)
            if exam.batch is not None:
                roster = roster.filter(batch=exam.batch)
            roster = roster.order_by("roll", "name")
            saved = {e.student_id: e for e in exam.entries.select_related("student")}
            rows = [serialize_entry(exam, s, saved.get(s.pk)) for s in roster]
            return ok(rows, message="Results fetched")
        rows = (request.data or {}).get("entries") if isinstance(request.data, dict) else None
        if rows is None:
            rows = []
        if not isinstance(rows, list):
            return error("Expected a list of result entries.")
        count = 0
        for row in rows:
            if not isinstance(row, dict):
                continue
            student = Student.find(row.get("studentId", ""))
            if not student:
                continue
            try:
                marks = float(row.get("marksObtained") or 0)
            except (TypeError, ValueError):
                continue
            SchoolResultEntry.objects.update_or_create(
                exam=exam,
                student=student,
                defaults={"student_name": student.name, "marks_obtained": marks},
            )
            count += 1
        return ok({"saved": count}, message=f"{count} marks saved")


class ParentResultsView(EnvelopeMixin, ModelViewSet):
    http_method_names = ["get"]

    def list(self, request, *args, **kwargs):
        from core.frontend_views import my_students

        student_id = str(request.query_params.get("studentId") or "")
        student = Student.find(student_id)
        if not student:
            return error("Student not found.", status=404)
        user = getattr(request, "user", None)
        if user is not None and getattr(user, "role", "") == "parent":
            allowed = {s.pk for s in my_students(user)}
            if student.pk not in allowed:
                return error("Not your child.", status=403)
        rows = []
        for entry in (
            SchoolResultEntry.objects.filter(student=student, exam__status=SchoolExam.Status.PUBLISHED)
            .select_related("exam")
            .order_by("-exam__exam_date")
        ):
            exam = entry.exam
            marks = float(entry.marks_obtained or 0)
            full = float(exam.full_marks or 0)
            rows.append(
                {
                    "examId": str(exam.pk),
                    "examName": exam.name,
                    "examDate": as_date_iso(exam.exam_date),
                    "fullMarks": full,
                    "passMarks": float(exam.pass_marks or 0),
                    "published": True,
                    "marksObtained": marks,
                    "grade": grade_from_marks(marks, full),
                }
            )
        return ok(rows, message="Student results fetched")
