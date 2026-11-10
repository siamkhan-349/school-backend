"""Cycle dues: recurring FeeItems accrue StudentFee rows over time.

A FeeItem with cycle_days > 0 (e.g. 30 ~= monthly) creates one StudentFee
row per cycle per active student. The first row is created at admission;
this module creates every later row, on the monthly job and on the manual
"Generate dues" button, so a missing cron run never loses money — the next
run catches up every overdue cycle up to ``as_of``.
"""

import datetime
from decimal import Decimal

RECURRING_FEE_TYPES = {"monthly", "tuition", "transport"}


def fee_name_slug(name):
    """Storage key for a fee name (old rows keep slugs like "admission")."""
    import re

    slug = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")
    return slug or str(name or "").strip()


def catalog_for_student(unit, department=None, section=None):
    """Merged active FeeItems for a student's scope.

    Precedence is least → most specific: class-common, department,
    section, department+section. The most specific row wins per fee name,
    so a section can override only the fees that differ for that section.
    """
    from finance.models import FeeItem

    if unit is None:
        return []
    merged = {}
    scopes = [(None, None)]
    if department is not None:
        scopes.append((department, None))
    if section is not None:
        scopes.append((None, section))
    if department is not None and section is not None:
        scopes.append((department, section))
    for dep, sec in scopes:
        for item in FeeItem.objects.filter(
            unit=unit, department=dep, section=sec, is_active=True
        ):
            merged[item.name.strip().lower()] = item
    return sorted(merged.values(), key=lambda i: i.name.lower())


def _cycles_overdue(last_for, cycle_days, as_of):
    """Due dates after ``last_for`` up to ``as_of``.

    Monthly fees (cycle_days 30) accrue on the 1st of each month —
    school rule: every month's beton lands on the 1st, no matter which
    day the student was admitted. Other cycles stay day-based.
    """
    if cycle_days == 30:
        dates = []
        year, month = last_for.year, last_for.month
        guard = 0
        while guard < 36:
            if month == 12:
                year, month = year + 1, 1
            else:
                month += 1
            first = datetime.date(year, month, 1)
            if first > as_of:
                break
            dates.append(first)
            guard += 1
        return dates
    dates = []
    nxt = last_for + datetime.timedelta(days=cycle_days)
    guard = 0
    while nxt <= as_of and guard < 36:
        dates.append(nxt)
        nxt = nxt + datetime.timedelta(days=cycle_days)
        guard += 1
    return dates


def generate_cycle_dues(as_of=None, unit=None, dry_run=False):
    """Accrue recurring dues for active students up to ``as_of``.

    Returns {"created": int, "students": int, "rows": [...]}. Idempotent:
    a (student, fee_item, due_for) triple is never created twice.
    """
    from finance.models import FeeItem
    from students.models import Student, StudentFee

    from core.schooltime import local_today

    as_of = as_of or local_today()
    if isinstance(as_of, datetime.datetime):
        as_of = as_of.date()

    students = Student.objects.filter(status=Student.Status.ACTIVE)
    if unit is not None:
        students = students.filter(unit=unit)
    students = students.select_related("unit", "department", "section")

    created = 0
    affected = set()
    preview = []
    for student in students:
        items = catalog_for_student(
            student.unit, student.department, student.section
        )
        recurring = [i for i in items if (i.cycle_days or 0) > 0]
        if not recurring:
            continue
        for item in recurring:
            existing = StudentFee.objects.filter(
                student=student, fee_item=item
            ).order_by("-due_for", "-id")
            if existing.exists():
                last = existing.first()
                last_for = last.due_for or last.created_at.date()
            else:
                # Legacy row matched by name/key (admitted before FeeItem):
                # continue its cycle instead of double-charging month one.
                legacy = (
                    StudentFee.objects.filter(student=student)
                    .filter(fee_type__iexact=item.name)
                    .order_by("-due_for", "-id")
                    .first()
                )
                if legacy is None and item.name:
                    legacy = (
                        StudentFee.objects.filter(
                            student=student, fee_type__iexact=fee_name_slug(item.name)
                        )
                        .order_by("-due_for", "-id")
                        .first()
                    )
                if legacy is not None:
                    if not legacy.fee_item_id:
                        legacy.fee_item = item
                        legacy.save(update_fields=["fee_item"])
                    last_for = legacy.due_for or legacy.created_at.date()
                else:
                    # No charge yet for this recurring fee: start the clock
                    # at admission (or today) without back-charging.
                    base = student.admission_date or as_of
                    first_for = base
                    if first_for > as_of:
                        continue
                    row_info = {
                        "student": student.name,
                        "fee": item.name,
                        "due_for": first_for.isoformat(),
                        "amount": float(item.amount or 0),
                    }
                    if dry_run:
                        preview.append(row_info)
                        continue
                    StudentFee.objects.create(
                        student=student,
                        fee_type=item.name,
                        fee_name=item.name,
                        fee_item=item,
                        amount=item.amount or Decimal(0),
                        due_for=first_for,
                        source=StudentFee.Source.CYCLE,
                    )
                    student.total_amount = (student.total_amount or 0) + (
                        item.amount or Decimal(0)
                    )
                    student.due_amount = (student.total_amount or 0) - (
                        student.paid_amount or 0
                    )
                    student.save(
                        update_fields=["total_amount", "due_amount"]
                    )
                    created += 1
                    affected.add(student.pk)
                    continue
            for due_for in _cycles_overdue(last_for, item.cycle_days, as_of):
                if StudentFee.objects.filter(
                    student=student, fee_item=item, due_for=due_for
                ).exists():
                    continue
                row_info = {
                    "student": student.name,
                    "fee": item.name,
                    "due_for": due_for.isoformat(),
                    "amount": float(item.amount or 0),
                }
                if dry_run:
                    preview.append(row_info)
                    continue
                StudentFee.objects.create(
                    student=student,
                    fee_type=item.name,
                    fee_name=item.name,
                    fee_item=item,
                    amount=item.amount or Decimal(0),
                    due_for=due_for,
                    source=StudentFee.Source.CYCLE,
                )
                student.total_amount = (student.total_amount or 0) + (
                    item.amount or Decimal(0)
                )
                student.due_amount = (student.total_amount or 0) - (
                    student.paid_amount or 0
                )
                student.save(update_fields=["total_amount", "due_amount"])
                created += 1
                affected.add(student.pk)
    _ = FeeItem  # keep import used for linters that prune re-imports
    return {"created": created, "students": len(affected), "rows": preview}
