"""Late fee day-wise detail API (audit view behind a consolidated fee row)."""

from rest_framework.views import APIView

from core.api import EnvelopeMixin, ok
from core.permissions import ModuleGatePermission
from core.school import alias_params, error
from students.models import Student, StudentFee
from students.permissions import IsManagementStaffOrReadOnly

from .late_fees import month_bounds, serialize_late_entry
from .models import LateFeeEntry


class StudentLateDaysView(EnvelopeMixin, APIView):
    """GET /fees/late-days?studentId=&month=YYYY-MM (or &feeRowId=).

    Returns every late-fee entry in that month (effective and voided, for
    audit). A consolidated monthly StudentFee row points at the same month via
    its dueFor; the student fee serializer exposes ``lateDays`` so the UI can
    offer "View days" only on late-fee rows.
    """

    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def get(self, request):
        params = alias_params(request.query_params)
        student_id = str(params.get("studentId") or "").strip()
        student = Student.find(student_id) if student_id else None
        if not student:
            return error("Student not found.", status=404)

        row = None
        month_text = str(params.get("month") or "").strip()
        raw_row = params.get("feeRowId", params.get("rowId"))
        if raw_row not in (None, ""):
            text = str(raw_row).strip()
            if not text.isdigit():
                return error("Fee row is required.")
            row = StudentFee.objects.filter(pk=int(text), student=student).first()
            if row is None:
                return error("Fee row not found for this student.", status=404)
            if row.due_for:
                month_text = row.due_for.strftime("%Y-%m")

        raw_month = month_text[:7]
        try:
            year, month = (int(part) for part in raw_month.split("-"))
            if not 1 <= month <= 12:
                raise ValueError
        except (TypeError, ValueError):
            return error("Month must be YYYY-MM.")

        start, end = month_bounds(year, month)
        entries = list(
            LateFeeEntry.objects.filter(
                student=student,
                date__gte=start,
                date__lt=end,
            ).order_by("date", "id")
        )
        active = [e for e in entries if e.status == LateFeeEntry.Status.ACTIVE]
        billed = float(row.amount or 0) if row is not None else round(
            sum(float(e.billed_amount or 0) for e in active), 2
        )
        data = {
            "studentId": str(student.pk),
            "studentName": student.name,
            "feeRowId": row.pk if row is not None else None,
            "month": f"{year:04d}-{month:02d}",
            "dueFor": start.isoformat(),
            "lateDays": len(active),
            "billedTotal": billed,
            "feeRow": (
                {
                    "id": row.pk,
                    "name": row.fee_name or row.fee_type,
                    "amount": float(row.amount or 0),
                    "waivedAmount": float(row.waived_amount or 0),
                    "netAmount": float(row.net_amount),
                    "dueFor": row.due_for.isoformat() if row.due_for else "",
                    "source": row.source,
                }
                if row is not None
                else None
            ),
            "days": [serialize_late_entry(entry) for entry in entries],
        }
        return ok(data, message="Late fee days retrieved")
