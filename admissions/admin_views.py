"""Office review endpoints for admission applications.

Superadmin / admin / accountant alike (IsManagementRole — the same class
student creation uses), module-gated on ``online_apply``. Deletes stay
admin-only inline, mirroring how student deletion is restricted.

The workflow: pending → approved (office liked it) / rejected → the
approved one is opened in the admit form prefilled, and once the student
row exists the convert call stamps ``admitted`` + links the student.
"""

from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from core.api import EnvelopePagination, ok
from core.permissions import ModuleGatePermission
from core.photos import delete_photo
from students.models import Student
from students.permissions import IsManagementRole

from .models import AdmissionApplication
from .serializers import application_data, application_row_data

# Statuses the office may set directly. ``admitted`` only via /convert so a
# mis-click can never claim a student that was never created.
_REVIEWABLE_STATUSES = (
    AdmissionApplication.Status.PENDING,
    AdmissionApplication.Status.APPROVED,
    AdmissionApplication.Status.REJECTED,
)


def _is_admin(user):
    return bool(
        user
        and user.is_authenticated
        and user.role in (User.Role.SUPERADMIN, User.Role.ADMIN)
    )


class AdmissionApplicationListCreateView(APIView):
    """``GET /admission-applications`` — list + status filter + search."""

    permission_classes = [IsManagementRole, ModuleGatePermission]

    def get(self, request):
        rows = AdmissionApplication.objects.select_related(
            "unit", "department", "section", "reviewed_by", "converted_student"
        )
        status_filter = request.query_params.get("status", "").strip()
        if status_filter in AdmissionApplication.Status.values:
            rows = rows.filter(status=status_filter)
        search = request.query_params.get("search", "").strip()
        if search:
            rows = rows.filter(
                Q(application_no__iexact=search)
                | Q(name__icontains=search)
                | Q(guardian_name__icontains=search)
                | Q(guardian_phone__icontains=search)
            )

        # Tab badges reflect the WHOLE set, not the filtered slice.
        counts = {
            item["status"]: item["n"]
            for item in AdmissionApplication.objects.values("status").annotate(n=Count("id"))
        }

        paginator = EnvelopePagination()
        page = paginator.paginate_queryset(rows, request, view=self)
        if page is None:
            page = rows
        paginator_page = paginator.page
        return ok(
            {
                "items": [application_row_data(row) for row in page],
                "counts": {key: counts.get(key, 0) for key in AdmissionApplication.Status.values},
                "pagination": {
                    "page": paginator_page.number,
                    "perPage": paginator.get_page_size(request),
                    "total": paginator_page.paginator.count,
                },
            },
            message="Applications retrieved",
        )


class AdmissionApplicationDetailView(APIView):
    """``GET/DELETE /admission-applications/<pk>``."""

    permission_classes = [IsManagementRole, ModuleGatePermission]

    def get(self, request, pk):
        row = get_object_or_404(AdmissionApplication, pk=pk)
        return ok(application_data(row), message="Application retrieved")

    def delete(self, request, pk):
        if not _is_admin(request.user):
            return Response(
                {
                    "success": False,
                    "message": "Only admin accounts can delete applications.",
                    "errors": {},
                },
                status=403,
            )
        row = get_object_or_404(AdmissionApplication, pk=pk)
        delete_photo(row.photo)
        row.delete()
        return ok(None, message="Application deleted")


class AdmissionApplicationStatusView(APIView):
    """``PATCH /admission-applications/<pk>/status`` — approve / reject."""

    permission_classes = [IsManagementRole, ModuleGatePermission]

    def patch(self, request, pk):
        row = get_object_or_404(AdmissionApplication, pk=pk)
        payload = request.data or {}
        new_status = str(payload.get("status") or "").strip()
        if new_status not in _REVIEWABLE_STATUSES:
            return Response(
                {
                    "success": False,
                    "message": "Status must be pending, approved or rejected.",
                    "errors": {},
                },
                status=400,
            )
        row.status = new_status
        row.review_note = str(payload.get("reviewNote") or "").strip()[:2000]
        row.reviewed_by = request.user
        row.reviewed_at = timezone.now()
        row.save(update_fields=["status", "review_note", "reviewed_by", "reviewed_at"])
        return ok(application_data(row), message="Application updated")


class AdmissionApplicationConvertView(APIView):
    """``PATCH /admission-applications/<pk>/convert`` — link the new student.

    The admit form creates the Student row itself (roll / section / session
    / fees stay office-controlled); on success it calls here with the
    student's id so the application closes as admitted.
    """

    permission_classes = [IsManagementRole, ModuleGatePermission]

    def patch(self, request, pk):
        row = get_object_or_404(AdmissionApplication, pk=pk)
        if row.status == AdmissionApplication.Status.ADMITTED:
            return ok(application_data(row), message="Application already admitted")
        try:
            student_id = int(str((request.data or {}).get("studentId") or "0"))
        except ValueError:
            student_id = 0
        student = Student.objects.filter(pk=student_id).first()
        if student is None:
            return Response(
                {
                    "success": False,
                    "message": "A valid studentId is required.",
                    "errors": {},
                },
                status=400,
            )
        row.status = AdmissionApplication.Status.ADMITTED
        row.converted_student = student
        row.reviewed_by = request.user
        row.reviewed_at = timezone.now()
        row.save(
            update_fields=[
                "status",
                "converted_student",
                "reviewed_by",
                "reviewed_at",
            ]
        )
        return ok(application_data(row), message="Application closed as admitted")
