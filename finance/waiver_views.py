"""Fee waiver API: single row waive + class/section month bulk waive."""

from rest_framework.views import APIView

from academics.models import Department, Section, Unit
from core.api import EnvelopeMixin, ok
from core.permissions import ModuleGatePermission
from core.school import alias_params, error
from students.models import Student
from students.permissions import IsManagementStaffOrReadOnly

from .waivers import (
    bulk_waive_month,
    bulk_waive_preview,
    parse_month_key,
    waive_fee_row,
)


def _resolve_scope(payload):
    """Return (unit, section, department, month_bounds, err) for a bulk call."""
    data = alias_params(payload)
    class_id = str(data.get("classId") or data.get("unitId") or "").strip()
    unit = Unit.objects.filter(public_id=class_id).first()
    if not unit:
        return None, None, None, None, error("Class not found.")

    section = None
    raw_section = str(
        data.get("sectionId") or data.get("batchId") or ""
    ).strip()
    if raw_section:
        section = Section.objects.filter(public_id=raw_section).first()
        if not section:
            return None, None, None, None, error("Section not found.")
        if section.unit_id != unit.id:
            return None, None, None, None, error(
                "Section does not belong to this class."
            )

    department = None
    raw_department = str(data.get("departmentId") or "").strip()
    if raw_department:
        department = Department.objects.filter(
            public_id=raw_department
        ).first()
        if not department:
            return None, None, None, None, error("Department not found.")
        if department.unit_id != unit.id:
            return None, None, None, None, error(
                "Department does not belong to this class."
            )

    bounds = parse_month_key(data.get("month"))
    if bounds is None:
        return None, None, None, None, error("Month must be YYYY-MM.")
    return unit, section, department, bounds, None


class StudentFeeWaiveView(EnvelopeMixin, APIView):
    """POST /fees/waive - permanently waive unpaid amount on one fee row.

    Body: studentId, feeRowId, amount? (blank = full unpaid remainder),
    reason? (optional). Paid rows and already-paid portions are never touched.
    """

    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def post(self, request):
        payload = alias_params(request.data)
        student_id = str(payload.get("studentId") or "").strip()
        student = Student.find(student_id) if student_id else None
        if not student:
            return error("Student not found.", status=404)
        raw_row = payload.get("feeRowId", payload.get("rowId", payload.get("id")))
        text_row = str(raw_row if raw_row is not None else "").strip()
        if not text_row.isdigit():
            return error("Fee row is required.")
        row_id = int(text_row)
        try:
            result = waive_fee_row(
                student.pk,
                row_id,
                raw_amount=payload.get("amount"),
                reason=payload.get("reason") or payload.get("notes") or "",
                user=request.user,
            )
        except LookupError as exc:
            return error(str(exc), status=404)
        except ValueError as exc:
            return error(str(exc))
        waived = result["waivedNow"]
        waived_text = f"{waived:.2f}".rstrip("0").rstrip(".")
        return ok(
            result,
            message=f"Waived {waived_text} from {result['name']}.",
        )


class BulkMonthWaiveView(EnvelopeMixin, APIView):
    """GET preview / POST apply a month waiver for a class or section.

    GET  ?classId=&sectionId=&departmentId=&month=YYYY-MM returns the unpaid
         rows grouped by fee name (amount + student count) before confirmation.
    POST same scope + feeNames[] (omit = all fees; empty list is rejected) +
         reason? waives the unpaid remainder of each matching row. Idempotent:
         already waived/paid rows are skipped.
    """

    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def get(self, request):
        unit, section, department, bounds, err = _resolve_scope(
            request.query_params
        )
        if err:
            return err
        start, end = bounds
        data = bulk_waive_preview(unit, section, start, end, department)
        data["classId"] = unit.public_id
        data["sectionId"] = section.public_id if section else None
        data["departmentId"] = department.public_id if department else None
        return ok(data, message="Waiver preview retrieved")

    def post(self, request):
        unit, section, department, bounds, err = _resolve_scope(request.data)
        if err:
            return err
        payload = alias_params(request.data)
        raw_fees = payload.get("feeNames", payload.get("fees"))
        selected_names = None
        if raw_fees is not None:
            if isinstance(raw_fees, str):
                raw_fees = [raw_fees]
            if not isinstance(raw_fees, (list, tuple)):
                return error("feeNames must be a list of fee names.")
            selected_names = [
                str(name or "").strip()
                for name in raw_fees
                if str(name or "").strip()
            ]
            if not selected_names:
                return error("Select at least one fee to waive.")
        start, end = bounds
        try:
            result = bulk_waive_month(
                unit,
                section,
                start,
                end,
                start.strftime("%Y-%m"),
                selected_names=selected_names,
                reason=payload.get("reason") or payload.get("notes") or "",
                user=request.user,
                department=department,
            )
        except ValueError as exc:
            return error(str(exc))
        rows = int(result.get("rows") or 0)
        if rows:
            message = (
                f"Waived {rows} fee row(s) for "
                f"{int(result.get('students') or 0)} student(s)."
            )
        else:
            message = "No unpaid dues matched this waiver."
        return ok(result, message=message)
