import datetime

from django.db import models as dj_models
from django.db.models import Q
from rest_framework import decorators, permissions, response, status, viewsets

from academics.models import Routine
from academics.serializers import RoutineSerializer
from attendance.models import StudentAttendance
from attendance.serializers import StudentAttendanceSerializer
from exams.serializers import OmrMarkSerializer, ResultEntrySerializer
from finance.models import Payment
from finance.serializers import PaymentSerializer

from .models import Student
from .permissions import (
    IsManagementStaffOrReadOnly,
    IsStaffWriteOrReadOnly,
    STAFF_ROLES,
)
from .serializers import StudentSerializer

DAY_ORDER = {"Sat": 0, "Sun": 1, "Mon": 2, "Tue": 3, "Wed": 4, "Thu": 5, "Fri": 6}


class StudentViewSet(viewsets.ModelViewSet):
    queryset = Student.objects.select_related(
        "unit", "batch"
    ).prefetch_related("studentsubjects__subject", "guardian", "payments")
    serializer_class = StudentSerializer
    permission_classes = (IsManagementStaffOrReadOnly,)
    # Digits only: a student is named by number now, and letting any token
    # through would have the key lookup raise instead of returning a 404.
    lookup_value_regex = r"\d+"

    def get_queryset(self):
        qs = super().get_queryset()
        params = self.request.query_params

        q = params.get("q", "").strip()
        if q:
            qs = qs.filter(
                Q(name__icontains=q)
            )

        unit_public_id = params.get("classroom", "").strip()
        if unit_public_id:
            qs = qs.filter(unit__public_id=unit_public_id)

        batch_public_id = params.get("batch", "").strip()
        if batch_public_id:
            qs = qs.filter(batch__public_id=batch_public_id)

        student_status = params.get("status", "").strip()
        if student_status:
            qs = qs.filter(status=student_status)

        return qs

    @staticmethod
    def _duplicate_error(exc, request):
        if request.method in ("POST", "PUT", "PATCH"):
            return response.Response(
                {"detail": "A student with these class, batch and roll already exists."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        raise exc

    def create(self, request, *args, **kwargs):
        try:
            return super().create(request, *args, **kwargs)
        except Exception as exc:
            return self._duplicate_error(exc, request)

    def update(self, request, *args, **kwargs):
        try:
            return super().update(request, *args, **kwargs)
        except Exception as exc:
            return self._duplicate_error(exc, request)

    def partial_update(self, request, *args, **kwargs):
        try:
            return super().partial_update(request, *args, **kwargs)
        except Exception as exc:
            return self._duplicate_error(exc, request)

    # ---------- attendance ----------

    @decorators.action(
        detail=True,
        methods=["get", "post"],
        url_path="attendance",
        permission_classes=(IsStaffWriteOrReadOnly,),
    )
    def attendance(self, request, pk=None):
        student = self.get_object()

        if request.method == "POST":
            serializer = StudentAttendanceSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            date = serializer.validated_data["date"]
            att_status = serializer.validated_data["status"]
            att, created = StudentAttendance.objects.update_or_create(
                student=student,
                unit=student.unit,
                batch=student.batch,
                date=date,
                defaults={"status": att_status},
            )
            data = StudentAttendanceSerializer(att).data
            return response.Response(
                data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK
            )

        try:
            date_from = datetime.date.fromisoformat(
                request.query_params.get("from", "")
            )
        except ValueError:
            date_from = datetime.date.today() - datetime.timedelta(days=30)

        try:
            date_to = datetime.date.fromisoformat(request.query_params.get("to", ""))
        except ValueError:
            date_to = datetime.date.today()

        qs = student.attendances.filter(
            date__range=(date_from, date_to)
        ).select_related("unit", "batch")
        return response.Response(StudentAttendanceSerializer(qs, many=True).data)

    @decorators.action(
        detail=True,
        methods=["get"],
        url_path="attendance/summary",
        permission_classes=(permissions.IsAuthenticated,),
    )
    def attendance_summary(self, request, pk=None):
        student = self.get_object()
        try:
            date_from = datetime.date.fromisoformat(
                request.query_params.get("from", "")
            )
        except ValueError:
            date_from = datetime.date.today() - datetime.timedelta(days=30)

        try:
            date_to = datetime.date.fromisoformat(request.query_params.get("to", ""))
        except ValueError:
            date_to = datetime.date.today()

        rows = (
            student.attendances.filter(date__range=(date_from, date_to))
            .values("status")
            .annotate(count=dj_models.Count("id"))
        )
        summary = {row["status"]: row["count"] for row in rows}
        return response.Response(
            {
                "from": date_from,
                "to": date_to,
                "total_days": sum(summary.values()),
                "present": summary.get("present", 0),
                "absent": summary.get("absent", 0),
                "late": summary.get("late", 0),
                "leave": summary.get("leave", 0),
                "holiday": summary.get("holiday", 0),
            }
        )

    # ---------- fees & payments ----------

    @decorators.action(
        detail=True,
        methods=["get"],
        url_path="fees",
        permission_classes=(permissions.IsAuthenticated,),
    )
    def fees(self, request, pk=None):
        student = self.get_object()
        break_down = (
            Payment.objects.filter(student=student)
            .values("fee_type")
            .annotate(
                count=dj_models.Count("id"),
                total_amount=dj_models.Sum("amount"),
                total_paid=dj_models.Sum("paid"),
                total_due=dj_models.Sum("due"),
            )
        )
        return response.Response(
            {
                "total_amount": student.total_amount,
                "paid_amount": student.paid_amount,
                "due_amount": student.due_amount,
                "breakdown": list(break_down),
            }
        )

    @decorators.action(
        detail=True,
        methods=["get", "post"],
        url_path="payments",
        permission_classes=(IsManagementStaffOrReadOnly,),
    )
    def payments(self, request, pk=None):
        student = self.get_object()

        if request.method == "POST":
            serializer = PaymentSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            serializer.save(student=student)
            return response.Response(
                serializer.data, status=status.HTTP_201_CREATED
            )

        qs = student.payments.select_related("payment_method")
        fee_type = request.query_params.get("type", "").strip()
        if fee_type:
            qs = qs.filter(fee_type=fee_type)
        return response.Response(PaymentSerializer(qs, many=True).data)

    # ---------- results & OMR ----------

    @decorators.action(
        detail=True,
        methods=["get"],
        url_path="results",
        permission_classes=(permissions.IsAuthenticated,),
    )
    def results(self, request, pk=None):
        student = self.get_object()
        user = request.user
        qs = student.result_entries.select_related("result")
        if not (user.is_authenticated and user.role in STAFF_ROLES):
            qs = qs.filter(result__status="published")
        exam = request.query_params.get("exam", "").strip()
        if exam:
            qs = qs.filter(result_id=exam)
        return response.Response(ResultEntrySerializer(qs, many=True).data)

    @decorators.action(
        detail=True,
        methods=["get"],
        url_path="omr-marks",
        permission_classes=(permissions.IsAuthenticated,),
    )
    def omr_marks(self, request, pk=None):
        student = self.get_object()
        user = request.user
        qs = student.omr_marks.filter(refused_reason__isnull=True).select_related("exam")
        if not (user.is_authenticated and user.role in STAFF_ROLES):
            qs = qs.filter(exam__status__in=["published", "completed"])
        exam = request.query_params.get("exam", "").strip()
        if exam:
            qs = qs.filter(exam_id=exam)
        return response.Response(OmrMarkSerializer(qs, many=True).data)

    # ---------- routine ----------

    @decorators.action(
        detail=True,
        methods=["get"],
        url_path="routine",
        permission_classes=(permissions.IsAuthenticated,),
    )
    def routine(self, request, pk=None):
        student = self.get_object()
        qs = Routine.objects.filter(unit=student.unit, status="active")
        if student.batch_id:
            qs = qs.filter(batch=student.batch)
        qs = qs.select_related("unit", "batch", "subject", "teacher")
        items = list(qs)
        items.sort(key=lambda r: (DAY_ORDER.get(r.day, 9), r.start_time))
        return response.Response(RoutineSerializer(items, many=True).data)

    # ---------- combined overview ----------

    @decorators.action(
        detail=True,
        methods=["get"],
        url_path="overview",
        permission_classes=(permissions.IsAuthenticated,),
    )
    def overview(self, request, pk=None):
        student = self.get_object()
        profile = StudentSerializer(student).data

        recent_payments = PaymentSerializer(
            student.payments.select_related("payment_method")[:5], many=True
        ).data

        recent_results = ResultEntrySerializer(
            student.result_entries.select_related("result")
            .filter(result__status="published")[:10],
            many=True,
        ).data

        return response.Response(
            {
                "profile": profile,
                "fees": {
                    "total_amount": student.total_amount,
                    "paid_amount": student.paid_amount,
                    "due_amount": student.due_amount,
                },
                "recent_payments": recent_payments,
                "recent_results": recent_results,
            }
        )