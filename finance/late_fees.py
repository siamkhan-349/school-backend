"""Attendance-linked student late fees.

Flow
----
1. A rule lives per scope: section, class (unit) or global. The nearest scope
   wins completely (a section/class rule never falls back to or merges with the
   rule above it). No rule row at a scope means it inherits from above.
2. When a student's attendance is saved as ``late``, the winning rule is
   resolved for that date and one ``LateFeeEntry`` snapshots the rate, free
   days, cap and effective date. Attendance before the rule's ``effective_from``
   never creates an entry.
3. Active entries in the same calendar month roll up into ONE consolidated
   ``StudentFee`` row (source ``late_fee``) due on the 1st of that month. The
   row behaves like any other fee row for collection/waivers; the entries stay
   as the date-wise audit detail. The row is recomputed whenever late days
   change, until it has payment or a waiver against it.
4. Correcting attendance away from ``late`` voids the unpaid entry and
   re-syncs the month. Once the month's fee row has any paid/partial/waived
   amount it is locked: the entry and the row stay untouched so receipts are
   never rewritten behind the collector's back.
"""

from datetime import date
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from .waivers import EPS, _dec, allocate_fee_rows, money

LATE_FEE_NAME = "Late Fee"
MAX_MONEY = Decimal("9999999999.99")


def month_bounds(year, month):
    start = date(year, month, 1)
    end = date(year + (month == 12), (month % 12) + 1, 1)
    return start, end


def month_start_for(day):
    return date(day.year, day.month, 1)


def _coerce_day(value):
    """Model instances created with a string date keep it as a string; keep
    the fee service working on real ``date`` objects either way."""
    if isinstance(value, date):
        return value
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------

def resolve_late_fee_rule(unit, section=None):
    """Nearest rule row for this student's scope, or (None, "")."""
    from .models import LateFeeRule

    if section is not None:
        rule = LateFeeRule.objects.filter(section=section).first()
        if rule is not None:
            return rule, "section"
    if unit is not None:
        rule = LateFeeRule.objects.filter(
            unit=unit, section__isnull=True
        ).first()
        if rule is not None:
            return rule, "class"
    rule = LateFeeRule.objects.filter(
        unit__isnull=True, section__isnull=True
    ).first()
    if rule is not None:
        return rule, "global"
    return None, ""


def serialize_late_fee_rule(rule):
    if rule is None:
        return None
    return {
        "id": rule.pk,
        "scope": (
            "section" if rule.section_id else "class" if rule.unit_id else "global"
        ),
        "isEnabled": bool(rule.is_enabled),
        "amountPerLate": float(rule.amount_per_late or 0),
        "freeLateDays": int(rule.free_late_days or 0),
        "monthlyCap": float(rule.monthly_cap or 0),
        "effectiveFrom": (
            rule.effective_from.isoformat() if rule.effective_from else ""
        ),
    }


def validate_late_fee_rule(payload, existing=None):
    """Validate rule fields from camelCase payload; returns (values, error).

    Only keys present in ``payload`` are changed, so a partial edit keeps the
    rest of the existing rule. Amounts must be non-negative, and an enabled
    rule must charge something per late day.
    """
    from core.schooltime import local_today

    if not isinstance(payload, dict):
        return None, "Late fee rule must be an object."

    if existing is not None:
        values = {
            "is_enabled": bool(existing.is_enabled),
            "amount_per_late": money(existing.amount_per_late),
            "free_late_days": int(existing.free_late_days or 0),
            "monthly_cap": money(existing.monthly_cap),
            "effective_from": existing.effective_from,
        }
    else:
        values = {
            "is_enabled": False,
            "amount_per_late": Decimal("0.00"),
            "free_late_days": 0,
            "monthly_cap": Decimal("0.00"),
            "effective_from": local_today(),
        }

    if "isEnabled" in payload or "enabled" in payload:
        raw = payload.get("isEnabled", payload.get("enabled"))
        if isinstance(raw, str):
            values["is_enabled"] = raw.strip().lower() in ("1", "true", "yes", "on")
        else:
            values["is_enabled"] = bool(raw)

    if "amountPerLate" in payload or "amount" in payload:
        raw = payload.get("amountPerLate", payload.get("amount"))
        if raw in (None, ""):
            amount = Decimal("0")
        else:
            try:
                amount = Decimal(str(raw))
            except (InvalidOperation, TypeError, ValueError):
                return None, "Late fee amount must be a number."
        if not amount.is_finite() or amount < 0:
            return None, "Late fee amount cannot be negative."
        if amount > MAX_MONEY:
            return None, "Late fee amount is too large."
        values["amount_per_late"] = money(amount)

    if "freeLateDays" in payload or "freeDays" in payload:
        raw = payload.get("freeLateDays", payload.get("freeDays"))
        if raw in (None, ""):
            days = 0
        else:
            try:
                days = int(raw)
            except (TypeError, ValueError):
                return None, "Free late days must be a whole number."
        if days < 0 or days > 366:
            return None, "Free late days must be between 0 and 366."
        values["free_late_days"] = days

    if "monthlyCap" in payload or "cap" in payload:
        raw = payload.get("monthlyCap", payload.get("cap"))
        if raw in (None, ""):
            cap = Decimal("0")
        else:
            try:
                cap = Decimal(str(raw))
            except (InvalidOperation, TypeError, ValueError):
                return None, "Monthly cap must be a number."
        if not cap.is_finite() or cap < 0:
            return None, "Monthly cap cannot be negative."
        if cap > MAX_MONEY:
            return None, "Monthly cap is too large."
        values["monthly_cap"] = money(cap)

    if "effectiveFrom" in payload or "effective_from" in payload:
        raw = str(
            payload.get("effectiveFrom", payload.get("effective_from")) or ""
        ).strip()
        if not raw:
            values["effective_from"] = local_today()
        else:
            try:
                values["effective_from"] = date.fromisoformat(raw[:10])
            except ValueError:
                return None, "Effective from must be YYYY-MM-DD."

    if values["is_enabled"] and values["amount_per_late"] <= 0:
        return None, "Per-late amount must be greater than 0 when late fee is enabled."

    return values, ""


def save_late_fee_rule(payload, *, unit=None, section=None, user=None, existing=None):
    """Create/update a scoped rule. Raises ValueError on validation errors."""
    from .models import LateFeeRule

    if existing is None:
        existing = LateFeeRule.objects.filter(
            **(
                {"section": section}
                if section is not None
                else {"unit": unit, "section__isnull": True}
                if unit is not None
                else {"unit__isnull": True, "section__isnull": True}
            )
        ).first()
    values, err = validate_late_fee_rule(payload, existing)
    if err:
        raise ValueError(err)
    if section is not None and unit is None:
        unit = section.unit
    if existing is None:
        rule = LateFeeRule(unit=unit, section=section, **values)
    else:
        rule = existing
        for key, value in values.items():
            setattr(rule, key, value)
    if user is not None and getattr(user, "is_authenticated", False):
        rule.updated_by = user
    rule.save()
    return rule


def clear_late_fee_override(*, unit=None, section=None):
    """Remove a class/section override so the scope inherits again."""
    from .models import LateFeeRule

    if section is not None:
        qs = LateFeeRule.objects.filter(section=section)
    elif unit is not None:
        qs = LateFeeRule.objects.filter(unit=unit, section__isnull=True)
    else:
        return 0
    deleted, _ = qs.delete()
    return deleted


# ---------------------------------------------------------------------------
# Entries + monthly consolidated row
# ---------------------------------------------------------------------------

def _row_paid_state(student, row):
    """(paid, charge) for one fee row via the shared receipt allocator."""
    from students.models import StudentFee
    from .models import Payment

    rows = list(
        StudentFee.objects.filter(student=student).order_by("due_for", "id")
    )
    payments = list(Payment.objects.filter(student=student))
    ledger = allocate_fee_rows(rows, payments, student.due_amount)
    state = next((r for r in ledger if r["id"] == row.pk), None)
    if state is None:
        return 0.0, 0.0
    return float(state["paid"] or 0), float(state["charge"] or 0)


def row_is_locked(student, row):
    """True once any money has been paid or waived against this fee row.

    Paired/partial receipts and waivers are payment history; the late fee
    sync must never rewrite such a row (or the entries behind it).
    """
    if row is None:
        return False
    if float(getattr(row, "waived_amount", 0) or 0) > EPS:
        return True
    paid, charge = _row_paid_state(student, row)
    return paid > EPS and charge > EPS


def _compute_billing(entries):
    """Per-entry billed amounts after free days and the latest monthly cap."""
    raw = []
    total = Decimal("0.00")
    for index, entry in enumerate(entries):
        if index < int(entry.free_late_days or 0):
            amount = Decimal("0.00")
        else:
            amount = money(entry.per_late_amount)
        raw.append(amount)
        total += amount
    cap = money(entries[-1].monthly_cap) if entries else Decimal("0.00")
    billed = list(raw)
    if cap > 0 and total > cap:
        excess = total - cap
        for index in range(len(billed) - 1, -1, -1):
            if excess <= 0:
                break
            take = min(billed[index], excess)
            billed[index] -= take
            excess -= take
    return [money(value) for value in billed]


def _sync_month_locked(student, year, month):
    """Recompute the month's single StudentFee row from active entries.

    Caller must hold a row lock on ``student`` inside a transaction.
    """
    from students.models import StudentFee
    from .models import LateFeeEntry

    month_start, month_end = month_bounds(year, month)
    entries = list(
        LateFeeEntry.objects.select_for_update()
        .filter(
            student=student,
            status=LateFeeEntry.Status.ACTIVE,
            date__gte=month_start,
            date__lt=month_end,
        )
        .order_by("date", "id")
    )
    row = (
        StudentFee.objects.select_for_update()
        .filter(
            student=student,
            source=StudentFee.Source.LATE_FEE,
            due_for=month_start,
        )
        .order_by("pk")
        .first()
    )

    # Paid/waived month: keep the row and the entries as the payment history
    # already recorded them. New entries stay unbilled in this frozen month.
    if row is not None and row_is_locked(student, row):
        return row

    billed = _compute_billing(entries)
    new_amount = money(sum(billed, Decimal("0.00")))

    delta = Decimal("0.00")
    if new_amount <= Decimal("0.00"):
        if row is not None:
            delta -= money(row.amount)
            row.delete()
            row = None
    elif row is None:
        row = StudentFee.objects.create(
            student=student,
            fee_type=LATE_FEE_NAME,
            fee_name=LATE_FEE_NAME,
            amount=new_amount,
            due_for=month_start,
            source=StudentFee.Source.LATE_FEE,
        )
        delta += new_amount
    else:
        old_amount = money(row.amount)
        if old_amount != new_amount:
            row.amount = new_amount
            row.save(update_fields=["amount", "updated_at"])
        delta += new_amount - old_amount
        if row.fee_name != LATE_FEE_NAME or row.fee_type != LATE_FEE_NAME:
            row.fee_name = LATE_FEE_NAME
            row.fee_type = LATE_FEE_NAME
            row.save(update_fields=["fee_name", "fee_type", "updated_at"])

    if entries:
        for entry, amount in zip(entries, billed):
            entry.billed_amount = amount
            entry.fee_row = row
        LateFeeEntry.objects.bulk_update(
            entries, ["billed_amount", "fee_row"], batch_size=500
        )

    if delta != Decimal("0.00"):
        total = money(_dec(student.total_amount) + delta)
        paid = _dec(student.paid_amount)
        student.total_amount = total
        student.due_amount = money(total - paid)
        student.save(update_fields=["total_amount", "due_amount", "updated_at"])
    return row


def sync_month_late_fees(student, year, month):
    """Public monthly sync that takes the student row lock itself."""
    with transaction.atomic():
        locked = (
            type(student).objects.select_for_update().order_by("pk").get(pk=student.pk)
        )
        return _sync_month_locked(locked, year, month)


def record_late_attendance(attendance):
    """Create/reactivate the late-fee entry for a ``late`` attendance row.

    Idempotent: an already-active entry is left untouched (its rate snapshot
    must not drift when the rule is later edited). Returns the entry or None
    when the winning rule is absent/disabled/not yet effective.
    """
    from students.models import Student
    from .models import LateFeeEntry

    student = attendance.student
    day = _coerce_day(attendance.date)
    if day is None:
        return None
    unit = getattr(student, "unit", None) or getattr(attendance, "unit", None)
    section = (
        getattr(student, "section", None)
        if getattr(student, "section_id", None)
        else None
    )
    if unit is None:
        return None
    rule, _scope = resolve_late_fee_rule(unit, section)

    with transaction.atomic():
        # Lock only the student row: select_related on nullable section
        # would add a LEFT JOIN, which Postgres refuses with FOR UPDATE.
        locked = (
            Student.objects.select_for_update()
            .order_by("pk")
            .get(pk=student.pk)
        )
        entry = (
            LateFeeEntry.objects.select_for_update()
            .filter(student=locked, date=day)
            .first()
        )
        if entry is not None and entry.status == LateFeeEntry.Status.ACTIVE:
            return entry
        if (
            rule is None
            or not rule.is_enabled
            or rule.amount_per_late <= 0
            or (rule.effective_from and day < rule.effective_from)
        ):
            return None
        values = {
            "unit": unit,
            "section": section,
            "per_late_amount": money(rule.amount_per_late),
            "free_late_days": int(rule.free_late_days or 0),
            "monthly_cap": money(rule.monthly_cap),
        }
        if entry is None:
            entry = LateFeeEntry.objects.create(
                student=locked,
                date=day,
                status=LateFeeEntry.Status.ACTIVE,
                billed_amount=Decimal("0.00"),
                **values,
            )
        else:
            for key, value in values.items():
                setattr(entry, key, value)
            entry.status = LateFeeEntry.Status.ACTIVE
            entry.billed_amount = Decimal("0.00")
            entry.fee_row = None
            entry.voided_at = None
            entry.void_reason = ""
            entry.save()
        _sync_month_locked(locked, day.year, day.month)
        # Keep the caller's student instance in step with the locked copy so
        # a follow-up save/recalculate in the same request cannot write stale
        # total/due back to the database.
        student.total_amount = locked.total_amount
        student.paid_amount = locked.paid_amount
        student.due_amount = locked.due_amount
        entry.refresh_from_db()
        return entry


def void_late_for_date(student_id, day, reason="Attendance corrected"):
    """Void an unpaid late entry for one student/day and re-sync its month.

    Returns True only when an entry was actually voided. If the month's fee
    row already carries payment/waiver, nothing changes (locked history).
    """
    from students.models import Student, StudentFee
    from .models import LateFeeEntry

    day = _coerce_day(day)
    if day is None:
        return False
    with transaction.atomic():
        locked = (
            Student.objects.select_for_update()
            .order_by("pk")
            .filter(pk=student_id)
            .first()
        )
        if locked is None:
            return False
        entry = (
            LateFeeEntry.objects.select_for_update()
            .filter(student=locked, date=day, status=LateFeeEntry.Status.ACTIVE)
            .first()
        )
        if entry is None:
            return False
        month_start = month_start_for(day)
        row = (
            StudentFee.objects.select_for_update()
            .filter(
                student=locked,
                source=StudentFee.Source.LATE_FEE,
                due_for=month_start,
            )
            .order_by("pk")
            .first()
        )
        if row is not None and row_is_locked(locked, row):
            return False
        entry.status = LateFeeEntry.Status.VOID
        entry.billed_amount = Decimal("0.00")
        entry.voided_at = timezone.now()
        entry.void_reason = str(reason or "")[:255]
        entry.save(
            update_fields=[
                "status",
                "billed_amount",
                "voided_at",
                "void_reason",
                "updated_at",
            ]
        )
        _sync_month_locked(locked, day.year, day.month)
        return True


def sync_late_fees_after_attendance(records):
    """Hook for roster/tap/manual attendance writes.

    Late rows create/reactivate entries; non-late rows void any active entry
    on that day (only if one exists, so routine saves stay query-light).
    """
    from .models import LateFeeEntry

    records = [r for r in records if r is not None and _coerce_day(r.date) is not None]
    if not records:
        return
    for record in records:
        if record.status == "late":
            try:
                record_late_attendance(record)
            except Exception:
                # A fee snapshot must never block saving attendance; the
                # monthly sync can be re-run and leaves no partial state
                # because each entry/sync is atomic.
                import logging

                logging.getLogger(__name__).exception("late fee sync failed")
                continue

    non_late = [r for r in records if r.status != "late"]
    if not non_late:
        return
    pairs = {(r.student_id, _coerce_day(r.date)) for r in non_late}
    student_ids = {sid for sid, _day in pairs}
    dates = {day for _sid, day in pairs}
    existing = LateFeeEntry.objects.filter(
        student_id__in=student_ids,
        date__in=dates,
        status=LateFeeEntry.Status.ACTIVE,
    ).values_list("student_id", "date")
    for student_id, day in list(existing):
        if (student_id, day) in pairs:
            try:
                void_late_for_date(student_id, day)
            except Exception:
                continue


def late_day_count(student_id, month_start):
    """Active late days billed into the given month's consolidated row."""
    from .models import LateFeeEntry

    month_start = _coerce_day(month_start)
    if month_start is None:
        return 0
    month_start, month_end = month_bounds(month_start.year, month_start.month)
    return LateFeeEntry.objects.filter(
        student_id=student_id,
        status=LateFeeEntry.Status.ACTIVE,
        date__gte=month_start,
        date__lt=month_end,
    ).count()


def late_day_counts_for_students(student_ids):
    """One grouped query: ``{(student_id, year, month): active_late_days}``.

    The full student serializer emits the active late-day count on every
    late-fee due row. Counting per row/student turned a roster page into an
    N+1 query storm; grouping by student + calendar month keeps it to one
    query (and none at all when no late-fee rows are being serialized).
    """
    from django.db.models import Count
    from django.db.models.functions import ExtractMonth, ExtractYear

    from .models import LateFeeEntry

    ids = list({sid for sid in student_ids if sid is not None})
    if not ids:
        return {}
    rows = (
        LateFeeEntry.objects.filter(
            student_id__in=ids, status=LateFeeEntry.Status.ACTIVE
        )
        .annotate(_year=ExtractYear("date"), _month=ExtractMonth("date"))
        .values("student_id", "_year", "_month")
        .annotate(total=Count("pk"))
    )
    return {
        (row["student_id"], row["_year"], row["_month"]): row["total"]
        for row in rows
    }


def serialize_late_entry(entry):
    return {
        "id": entry.pk,
        "date": entry.date.isoformat() if entry.date else "",
        "status": entry.status,
        "billedAmount": float(entry.billed_amount or 0),
        "perLateAmount": float(entry.per_late_amount or 0),
        "freeLateDays": int(entry.free_late_days or 0),
        "monthlyCap": float(entry.monthly_cap or 0),
        "voidedAt": (
            timezone.localtime(entry.voided_at).isoformat()
            if entry.voided_at
            else ""
        ),
        "voidReason": entry.void_reason or "",
    }
