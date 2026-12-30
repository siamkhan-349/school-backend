"""Ad-hoc extra fees: push one charge onto current students.

FeeItem is the standard catalog that reaches students at admission or on
a cycle. ExtraFee covers the exam/tour/picnic charge that appears later:
applying it writes one StudentFee row per active student in scope, and
the normal Student Fee page takes it from there.
"""

from decimal import Decimal

from django.db import transaction
from django.utils import timezone


def students_for_scope(unit=None, department=None, section=None):
    """Active students inside an ExtraFee scope (unit null = whole school)."""
    from students.models import Student

    rows = Student.objects.filter(status=Student.Status.ACTIVE)
    if unit is not None:
        rows = rows.filter(unit=unit)
    if department is not None:
        rows = rows.filter(department=department)
    if section is not None:
        rows = rows.filter(section=section)
    return rows


@transaction.atomic
def apply_extra_fee(extra_fee):
    """Create missing dues for every active student in the fee's scope.

    Idempotent: a student already linked to this extra fee is skipped, so
    re-running after new admissions only charges the newcomers. Returns
    ``{"created": n, "students": total_in_scope, "skipped": n}``.
    """
    from students.models import Student, StudentFee

    students = list(
        students_for_scope(extra_fee.unit, extra_fee.department, extra_fee.section).only(
            "pk", "total_amount", "paid_amount"
        )
    )
    scope_count = len(students)
    already = set(
        StudentFee.objects.filter(extra_fee=extra_fee).values_list(
            "student_id", flat=True
        )
    )
    amount = extra_fee.amount or Decimal(0)
    new_dues = []
    changed_students = []
    for student in students:
        if student.pk in already:
            continue
        new_dues.append(
            StudentFee(
                student=student,
                fee_type=extra_fee.name,
                fee_name=extra_fee.name,
                amount=amount,
                due_for=extra_fee.due_for,
                source=StudentFee.Source.MANUAL,
                extra_fee=extra_fee,
            )
        )
        student.total_amount = (student.total_amount or Decimal(0)) + amount
        student.due_amount = (student.total_amount or Decimal(0)) - (
            student.paid_amount or Decimal(0)
        )
        changed_students.append(student)
    if new_dues:
        StudentFee.objects.bulk_create(new_dues, batch_size=500)
    if changed_students:
        Student.objects.bulk_update(
            changed_students, ["total_amount", "due_amount"], batch_size=500
        )
    created = len(new_dues)
    extra_fee.status = extra_fee.Status.APPLIED
    extra_fee.applied_at = extra_fee.applied_at or timezone.now()
    extra_fee.save(update_fields=["status", "applied_at", "updated_at"])
    return {
        "created": created,
        "students": scope_count,
        "skipped": scope_count - created,
    }


def _receipts_naming(student_ids, name):
    """How many receipts already mention this fee by name.

    The collection flow stores the fee name on the receipt and in its
    breakdown. Matching that name is the closest link the model has
    between a due and the money that paid it, so a hit is enough to stop
    a revert before balances drift.
    """
    from django.db.models import Q

    from .models import Payment

    needle = (name or "").strip().lower()
    if not needle or not student_ids:
        return 0
    found = 0
    # Prefilter in SQL: only receipts whose fee_type or breakdown text even
    # contains the name need the exact per-line Python check. This keeps the
    # memory/scan bounded by matching receipts instead of every historical
    # payment of every student in scope. Quotes/backslashes are escaped in a
    # JSON breakdown's text, so probe with the longest unescaped chunk there.
    probe = needle
    if any(ch in needle for ch in ('"', "\\")) or any(
        ord(ch) < 32 for ch in needle
    ):
        probe = ""
        chunk = []
        for ch in needle:
            if ch in ('"', "\\") or ord(ch) < 32:
                if len(chunk) > len(probe):
                    probe = "".join(chunk)
                chunk = []
            else:
                chunk.append(ch)
        if len(chunk) > len(probe):
            probe = "".join(chunk)
    rows = Payment.objects.filter(student_id__in=student_ids)
    if probe:
        rows = rows.filter(
            Q(fee_type__icontains=probe) | Q(breakdown__icontains=probe)
        )
    rows = rows.only("fee_type", "breakdown")
    for payment in rows:
        labels = [(payment.fee_type or "").strip().lower()]
        for line in payment.breakdown or []:
            if isinstance(line, dict):
                labels.append(str(line.get("feeName") or "").strip().lower())
                labels.append(str(line.get("feeType") or "").strip().lower())
        if needle in labels:
            found += 1
    return found


@transaction.atomic
def revert_extra_fee(extra_fee):
    """Remove the dues this fee created, unless a receipt already names it.

    Returns ``(result, error_message)``. ``result`` carries the number of
    students whose dues were removed.
    """
    from students.models import Student, StudentFee

    dues = StudentFee.objects.filter(extra_fee=extra_fee)
    student_ids = list(dues.values_list("student_id", flat=True))
    blocked = _receipts_naming(student_ids, extra_fee.name)
    if blocked:
        return None, (
            f"{blocked} receipt(s) already mention this fee. "
            "Delete those receipts before reverting."
        )
    totals = {}
    for row in dues:
        # Subtracting only the net charge keeps a previously waived portion
        # from being subtracted a second time from the student's total.
        net = (row.amount or Decimal(0)) - (
            getattr(row, "waived_amount", 0) or Decimal(0)
        )
        if net < 0:
            net = Decimal(0)
        totals[row.student_id] = totals.get(row.student_id, Decimal(0)) + net
    dues.delete()
    changed_students = []
    for student in Student.objects.filter(pk__in=totals):
        student.total_amount = max(
            Decimal(0),
            (student.total_amount or Decimal(0)) - totals[student.pk],
        )
        student.due_amount = (student.total_amount or Decimal(0)) - (
            student.paid_amount or Decimal(0)
        )
        changed_students.append(student)
    if changed_students:
        Student.objects.bulk_update(
            changed_students, ["total_amount", "due_amount"], batch_size=500
        )
    extra_fee.status = extra_fee.Status.CANCELLED
    extra_fee.save(update_fields=["status", "updated_at"])
    return {"removed": len(totals), "students": len(totals)}, None
