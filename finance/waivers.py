"""Fee waivers: permanently remove unpaid amounts without touching receipts.

The per-row ledger here mirrors ``utils/feeDues.ts`` on the frontend: receipts
are matched to ``StudentFee`` rows by (name, dueFor), overflow and legacy
receipts fall through oldest-first, and the stored student due is authoritative
when it says the account is already clear.
"""

from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.db import transaction
from django.utils import timezone

TWO_PLACES = Decimal("0.01")
EPS = 0.005


def _dec(value):
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value or 0))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0")


def money(value):
    return _dec(value).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def parse_month_key(value):
    """``YYYY-MM`` -> (first day, first day of next month), or None."""
    raw = str(value or "").strip()
    try:
        year, month = (int(part) for part in raw.split("-"))
        if not 1 <= month <= 12:
            return None
    except (TypeError, ValueError):
        return None
    start = date(year, month, 1)
    end = date(year + (month == 12), (month % 12) + 1, 1)
    return start, end


def allocate_fee_rows(fee_rows, payments, student_due_amount):
    """Attribute receipts to fee rows and return the per-row ledger.

    Each row's ``charge`` is the net payable amount (original minus waivers);
    receipts only ever pay that net amount, so a waiver can never swallow
    money that was already collected.
    """
    rows = []
    for fee in fee_rows:
        name = (fee.fee_name or fee.fee_type or "").strip()
        if not name:
            continue
        original = float(fee.amount or 0)
        waived = float(getattr(fee, "waived_amount", 0) or 0)
        rows.append(
            {
                "id": fee.pk or 0,
                "name": name,
                "name_key": name.lower(),
                "due_for": fee.due_for,
                "original": original,
                "waived": waived,
                "charge": max(0.0, original - waived),
                "paid": 0.0,
            }
        )
    rows.sort(key=lambda r: (r["due_for"] or date.min, r["id"]))
    by_key = {
        f'{r["name_key"]}||{r["due_for"].isoformat() if r["due_for"] else ""}': r
        for r in rows
    }

    def remaining(row):
        return max(0.0, row["charge"] - row["paid"])

    def allocate(name, due_for, amount):
        amount = float(amount or 0)
        if amount <= 0:
            return
        name_key = name.strip().lower()
        exact = by_key.get(f"{name_key}||{due_for}")
        if exact is not None:
            take = min(amount, remaining(exact))
            exact["paid"] += take
            amount -= take
            if amount <= 1e-9:
                return
        # Same fee name, oldest unpaid cycle first (FIFO overflow).
        for row in rows:
            if amount <= 1e-9:
                return
            if row["name_key"] == name_key and remaining(row) > 1e-9:
                take = min(amount, remaining(row))
                row["paid"] += take
                amount -= take
        # Legacy receipt written under an old head label / bundled amount:
        # any money left over still paid down this student's other rows.
        for row in rows:
            if amount <= 1e-9:
                return
            if remaining(row) > 1e-9:
                take = min(amount, remaining(row))
                row["paid"] += take
                amount -= take

    live_payments = [
        p
        for p in payments
        if p.status in ("paid", "partial")
    ]
    live_payments.sort(key=lambda p: (p.payment_date or date.min, p.id or 0))
    for payment in live_payments:
        lines = payment.breakdown or []
        attributions = []
        for line in lines:
            name = (line.get("feeName") or line.get("feeType") or "").strip()
            if not name:
                continue
            attributions.append(
                (
                    name,
                    str(line.get("dueFor") or "")[:10],
                    float(line.get("paid") or 0),
                )
            )
        if not attributions:
            attributions = [
                ((payment.fee_type or "").strip(), "", float(payment.paid or 0))
            ]
        for name, due_for, paid in attributions:
            if not name or paid <= 0:
                continue
            allocate(name, due_for, paid)

    # The stored balance is authoritative: a fully-paid student (due <= 0)
    # cannot owe any row, whatever the old receipt shape looks like.
    if float(student_due_amount or 0) <= EPS:
        for row in rows:
            row["paid"] = row["charge"]

    for row in rows:
        paid = min(row["paid"], row["charge"])
        row["paid"] = round(paid, 2)
        row["due"] = round(max(0.0, row["charge"] - paid), 2)
    return rows


def _waiver_result(student, row, waived, reason):
    return {
        "studentId": str(student.pk),
        "feeRowId": row.pk,
        "name": row.display_name,
        "dueFor": row.due_for.isoformat() if row.due_for else "",
        "originalAmount": float(row.amount or 0),
        "waivedAmount": float(row.waived_amount or 0),
        "waivedNow": float(waived),
        "netAmount": float(row.net_amount),
        "waiverReason": reason,
        "totalAmount": float(student.total_amount or 0),
        "paidAmount": float(student.paid_amount or 0),
        "dueAmount": float(student.due_amount or 0),
    }


def waive_fee_row(student_id, row_id, raw_amount=None, reason="", user=None):
    """Waive all/part of one fee row's unpaid remainder.

    Raises LookupError when the student/row is missing, ValueError for an
    invalid amount or a row with nothing unpaid.
    """
    from students.models import Student, StudentFee
    from .models import Payment

    with transaction.atomic():
        # Clear the model's related ordering before FOR UPDATE: ordering by
        # class/section would add nullable outer joins, which PostgreSQL
        # rejects for row locks.
        student = (
            Student.objects.select_for_update()
            .order_by("pk")
            .filter(pk=student_id)
            .first()
        )
        if not student:
            raise LookupError("Student not found.")
        row = (
            StudentFee.objects.select_for_update()
            .order_by("pk")
            .filter(pk=row_id, student=student)
            .first()
        )
        if not row:
            raise LookupError("Fee row not found for this student.")

        all_rows = list(
            StudentFee.objects.select_for_update()
            .filter(student=student)
            .order_by("due_for", "id")
        )
        payments = list(Payment.objects.filter(student=student))
        ledger = allocate_fee_rows(all_rows, payments, student.due_amount)
        state = next((r for r in ledger if r["id"] == row.pk), None)
        available = money(state["due"] if state else 0)
        if available <= 0:
            raise ValueError("This fee row has no unpaid amount left to waive.")

        student_due = max(Decimal("0.00"), money(student.due_amount))
        paid = _dec(student.paid_amount)
        total = _dec(student.total_amount)
        outstanding = min(student_due, max(Decimal("0.00"), total - paid))
        if outstanding <= 0:
            raise ValueError("This student has no outstanding balance to waive.")
        # Never waive more than the student's real balance can absorb (protects
        # against legacy rows whose stored due is smaller than the row ledger).
        available = min(available, outstanding)

        if raw_amount in (None, ""):
            waive = available
        else:
            try:
                requested = Decimal(str(raw_amount))
            except (InvalidOperation, TypeError, ValueError):
                raise ValueError("Waive amount must be a number.")
            if not requested.is_finite() or requested <= 0:
                raise ValueError("Waive amount must be greater than zero.")
            requested = money(requested)
            if requested > available:
                if requested > student_due:
                    raise ValueError(
                        "Waive amount cannot exceed the student's outstanding due."
                    )
                raise ValueError(
                    f"Waive amount cannot exceed this row's unpaid amount ({available})."
                )
            waive = requested

        reason = str(reason or "").strip()[:255]
        waived_before = _dec(row.waived_amount)
        new_waived = waived_before + waive
        if new_waived > _dec(row.amount):
            raise ValueError("Waive amount exceeds the original fee amount.")
        row.waived_amount = new_waived
        row.waiver_reason = reason
        row.waived_at = timezone.now()
        row.waived_by = user if getattr(user, "is_authenticated", False) else None
        row.save(
            update_fields=[
                "waived_amount",
                "waiver_reason",
                "waived_at",
                "waived_by",
                "updated_at",
            ]
        )

        student.total_amount = money(total - waive)
        student.due_amount = money(max(Decimal("0.00"), total - waive - paid))
        student.save(update_fields=["total_amount", "due_amount", "updated_at"])
        return _waiver_result(student, row, waive, reason)


def _scope_students(unit, section=None, department=None):
    from students.models import Student

    qs = Student.objects.filter(status=Student.Status.ACTIVE, unit=unit)
    if section is not None:
        qs = qs.filter(section=section)
    if department is not None:
        qs = qs.filter(department=department)
    return qs


def _monthly_ledger(students, month_start, month_end, rows_by_student, payments_by_student):
    """Yield (student, ledger_rows due in the selected month)."""
    for student in students:
        ledger = allocate_fee_rows(
            rows_by_student.get(student.pk, ()),
            payments_by_student.get(student.pk, ()),
            student.due_amount,
        )
        month_rows = [
            row
            for row in ledger
            if row["due"] > EPS
            and row["charge"] > 0
            and row["due_for"] is not None
            and month_start <= row["due_for"] < month_end
        ]
        if month_rows:
            yield student, month_rows


def bulk_waive_preview(unit, section, month_start, month_end, department=None):
    """Unpaid rows for one scope/month, grouped by fee name for the UI."""
    from django.db.models import Prefetch

    from students.models import StudentFee
    from .models import Payment

    students = list(
        _scope_students(unit, section, department)
        .order_by("pk")
        .prefetch_related(
            Prefetch("fee_breakdown", queryset=StudentFee.objects.all()),
            Prefetch(
                "payments",
                queryset=Payment.objects.filter(
                    status__in=[Payment.Status.PAID, Payment.Status.PARTIAL]
                ),
            ),
        )
    )
    rows_by_student = {
        s.pk: list(s.fee_breakdown.all()) for s in students
    }
    payments_by_student = {s.pk: list(s.payments.all()) for s in students}
    fees = {}
    total = Decimal("0.00")
    row_count = 0
    student_count = 0
    for student, month_rows in _monthly_ledger(
        students, month_start, month_end, rows_by_student, payments_by_student
    ):
        remaining_due = min(
            max(Decimal("0.00"), money(student.due_amount)),
            max(
                Decimal("0.00"),
                _dec(student.total_amount) - _dec(student.paid_amount),
            ),
        )
        if remaining_due <= 0:
            continue
        student_count += 1
        for row in month_rows:
            if remaining_due <= 0:
                break
            amount = min(money(row["due"]), remaining_due)
            if amount <= 0:
                continue
            remaining_due -= amount
            total += amount
            row_count += 1
            key = row["name_key"]
            bucket = fees.setdefault(
                key,
                {
                    "name": row["name"],
                    "amount": Decimal("0.00"),
                    "rows": 0,
                    "students": set(),
                },
            )
            bucket["amount"] += amount
            bucket["rows"] += 1
            bucket["students"].add(student.pk)
    fee_list = [
        {
            "name": bucket["name"],
            "amount": float(money(bucket["amount"])),
            "rows": bucket["rows"],
            "students": len(bucket["students"]),
        }
        for bucket in sorted(fees.values(), key=lambda b: b["name"].lower())
    ]
    return {
        "month": month_start.strftime("%Y-%m"),
        "students": student_count,
        "rows": row_count,
        "totalAmount": float(money(total)),
        "fees": fee_list,
    }


def bulk_waive_month(
    unit,
    section,
    month_start,
    month_end,
    month_key,
    selected_names=None,
    reason="",
    user=None,
    department=None,
):
    """Waive every unpaid row in scope/month (optionally only selected fees).

    ``selected_names`` None = every fee in that month; a set/list narrows the
    waiver to those fee names (case-insensitive). Runs in one transaction and
    is idempotent: rows already clear after the first call are skipped.
    """
    from students.models import Student, StudentFee
    from .models import Payment

    wanted = None
    if selected_names is not None:
        wanted = {
            str(name or "").strip().lower()
            for name in selected_names
            if str(name or "").strip()
        }
        if not wanted:
            raise ValueError("Select at least one fee to waive.")

    with transaction.atomic():
        student_ids = list(
            _scope_students(unit, section, department)
            .values_list("pk", flat=True)
        )
        students = list(
            Student.objects.select_for_update()
            .filter(pk__in=student_ids)
            .order_by("pk")
        )
        rows = list(
            StudentFee.objects.select_for_update()
            .filter(student_id__in=student_ids)
            .order_by("due_for", "id")
        )
        rows_by_student = {}
        row_by_id = {}
        for row in rows:
            rows_by_student.setdefault(row.student_id, []).append(row)
            row_by_id[row.pk] = row
        payments = list(
            Payment.objects.filter(
                student_id__in=student_ids,
                status__in=[Payment.Status.PAID, Payment.Status.PARTIAL],
            )
        )
        payments_by_student = {}
        for payment in payments:
            payments_by_student.setdefault(payment.student_id, []).append(payment)

        reason = str(reason or "").strip()[:255]
        now = timezone.now()
        actor = user if getattr(user, "is_authenticated", False) else None
        dirty_rows = []
        dirty_students = []
        total_waived = Decimal("0.00")
        row_count = 0
        student_count = 0
        fee_agg = {}

        for student, month_rows in _monthly_ledger(
            students, month_start, month_end, rows_by_student, payments_by_student
        ):
            if wanted is not None:
                month_rows = [
                    row for row in month_rows if row["name_key"] in wanted
                ]
            if not month_rows:
                continue
            student_due = max(Decimal("0.00"), money(student.due_amount))
            paid_total = _dec(student.paid_amount)
            total_before = _dec(student.total_amount)
            remaining_due = min(
                student_due, max(Decimal("0.00"), total_before - paid_total)
            )
            if remaining_due <= 0:
                continue
            waived_for_student = Decimal("0.00")
            for state in month_rows:
                if remaining_due <= 0:
                    break
                row = row_by_id.get(state["id"])
                if row is None:
                    continue
                available = money(state["due"])
                if available <= 0:
                    continue
                waive = min(available, remaining_due)
                if waive <= 0:
                    continue
                new_waived = _dec(row.waived_amount) + waive
                if new_waived > _dec(row.amount):
                    waive = max(Decimal("0.00"), _dec(row.amount) - _dec(row.waived_amount))
                    new_waived = _dec(row.waived_amount) + waive
                if waive <= 0:
                    continue
                row.waived_amount = new_waived
                row.waiver_reason = reason
                row.waived_at = now
                row.waived_by = actor
                dirty_rows.append(row)
                remaining_due -= waive
                waived_for_student += waive
                total_waived += waive
                row_count += 1
                bucket = fee_agg.setdefault(
                    state["name_key"],
                    {"name": state["name"], "amount": Decimal("0.00")},
                )
                bucket["amount"] += waive
            if waived_for_student > 0:
                student.total_amount = money(
                    _dec(student.total_amount) - waived_for_student
                )
                student.due_amount = money(
                    max(Decimal("0.00"), student.total_amount - paid_total)
                )
                dirty_students.append(student)
                student_count += 1

        if dirty_rows:
            StudentFee.objects.bulk_update(
                dirty_rows,
                [
                    "waived_amount",
                    "waiver_reason",
                    "waived_at",
                    "waived_by",
                    "updated_at",
                ],
                batch_size=500,
            )
        if dirty_students:
            Student.objects.bulk_update(
                dirty_students,
                ["total_amount", "due_amount", "updated_at"],
                batch_size=500,
            )

    return {
        "month": month_key,
        "students": student_count,
        "rows": row_count,
        "totalAmount": float(money(total_waived)),
        "fees": [
            {"name": bucket["name"], "amount": float(money(bucket["amount"]))}
            for bucket in sorted(fee_agg.values(), key=lambda b: b["name"].lower())
        ],
    }
