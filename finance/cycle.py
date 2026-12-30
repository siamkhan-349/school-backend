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
        while guard < 60:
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
    while nxt <= as_of and guard < 60:
        dates.append(nxt)
        nxt = nxt + datetime.timedelta(days=cycle_days)
        guard += 1
    return dates


def generate_cycle_dues(as_of=None, unit=None, dry_run=False, student_ids=None):
    """Accrue recurring dues for active students up to ``as_of``.

    Pass ``student_ids`` to limit the run to specific students (advance dues
    on the collect screen). Returns {"created": int, "students": int,
    "rows": [...]}. Idempotent: a (student, fee_item, due_for) triple is
    never created twice.
    """
    from django.db.models import Q
    from django.utils import timezone

    from finance.models import FeeItem
    from students.models import Student, StudentFee

    from core.schooltime import local_today

    as_of = as_of or local_today()
    if isinstance(as_of, datetime.datetime):
        as_of = as_of.date()

    students_qs = Student.objects.filter(status=Student.Status.ACTIVE)
    if unit is not None:
        students_qs = students_qs.filter(unit=unit)
    if student_ids is not None:
        students_qs = students_qs.filter(pk__in=list(student_ids))
    students = list(
        students_qs.select_related("unit", "department", "section")
    )
    if not students:
        return {"created": 0, "students": 0, "rows": []}

    # One query for every active catalog row; scope resolution is done in
    # memory below (was 4 queries per student + a per-item lookup).
    items_by_scope = {}
    items_qs = FeeItem.objects.filter(is_active=True)
    if unit is not None:
        items_qs = items_qs.filter(unit=unit)
    for item in items_qs:
        key = (item.unit_id, item.department_id, item.section_id)
        items_by_scope.setdefault(key, []).append(item)

    catalogs = {}

    def recurring_for(student):
        scope = (
            student.unit_id,
            student.department_id,
            student.section_id,
        )
        if scope in catalogs:
            return catalogs[scope]
        dep_id, sec_id = scope[1], scope[2]
        scopes = [(None, None)]
        if dep_id is not None:
            scopes.append((dep_id, None))
        if sec_id is not None:
            scopes.append((None, sec_id))
        if dep_id is not None and sec_id is not None:
            scopes.append((dep_id, sec_id))
        merged = {}
        for dep, sec in scopes:
            for item in items_by_scope.get(
                (scope[0], dep, sec), ()
            ):
                merged[item.name.strip().lower()] = item
        rows = [
            i
            for i in sorted(merged.values(), key=lambda i: i.name.lower())
            if (i.cycle_days or 0) > 0
        ]
        catalogs[scope] = rows
        return rows

    student_ids = [s.pk for s in students]
    recurring_ids = set()
    recurring_names = set()
    for student in students:
        for item in recurring_for(student):
            recurring_ids.add(item.pk)
            recurring_names.add(item.name)
            recurring_names.add(fee_name_slug(item.name))

    existing_rows = []
    if recurring_ids:
        type_filter = Q()
        for name in recurring_names:
            if name:
                type_filter |= Q(fee_type__iexact=name)
        existing_rows = list(
            StudentFee.objects.filter(student_id__in=student_ids)
            .filter(Q(fee_item_id__in=recurring_ids) | type_filter)
            .values(
                "id",
                "student_id",
                "fee_item_id",
                "fee_type",
                "due_for",
                "created_at",
            )
        )

    latest_by_item = {}
    existing_keys = set()
    rows_by_student = {}
    for row in existing_rows:
        rows_by_student.setdefault(row["student_id"], []).append(row)
        if row["fee_item_id"] is not None:
            key = (row["student_id"], row["fee_item_id"])
            prev = latest_by_item.get(key)
            if prev is None or (
                (row["due_for"] or datetime.date.min, row["id"])
                > (prev["due_for"] or datetime.date.min, prev["id"])
            ):
                latest_by_item[key] = row
            if row["due_for"] is not None:
                existing_keys.add(
                    (row["student_id"], row["fee_item_id"], row["due_for"])
                )

    now = timezone.now()
    created = 0
    affected = set()
    preview = []
    new_rows = []
    totals = {}
    stale_legacy = {}
    student_by_id = {s.pk: s for s in students}

    def latest_legacy(student, item):
        candidates = []
        wanted = [item.name]
        slug = fee_name_slug(item.name)
        if item.name and slug:
            wanted.append(slug)
        for row in rows_by_student.get(student.pk, ()):
            if row["fee_item_id"] == item.pk:
                continue
            fee_type = (row["fee_type"] or "").lower()
            if any(want.lower() == fee_type for want in wanted):
                candidates.append(row)
        if not candidates:
            return None
        return max(
            candidates,
            key=lambda r: (r["due_for"] or datetime.date.min, r["id"]),
        )

    def stage(student, item, due_for):
        nonlocal created
        row_info = {
            "student": student.name,
            "fee": item.name,
            "due_for": due_for.isoformat(),
            "amount": float(item.amount or 0),
        }
        if dry_run:
            preview.append(row_info)
            return
        key = (student.pk, item.pk, due_for)
        if key in existing_keys:
            return
        existing_keys.add(key)
        new_rows.append(
            StudentFee(
                created_at=now,
                updated_at=now,
                student=student,
                fee_type=item.name,
                fee_name=item.name,
                fee_item=item,
                amount=item.amount or Decimal(0),
                due_for=due_for,
                source=StudentFee.Source.CYCLE,
            )
        )
        totals[student.pk] = totals.get(student.pk, Decimal(0)) + (
            item.amount or Decimal(0)
        )
        created += 1
        affected.add(student.pk)

    for student in students:
        recurring = recurring_for(student)
        if not recurring:
            continue
        for item in recurring:
            last = latest_by_item.get((student.pk, item.pk))
            if last is not None:
                last_for = last["due_for"] or last["created_at"].date()
            else:
                # Legacy row matched by name/key (admitted before FeeItem):
                # continue its cycle instead of double-charging month one.
                legacy = latest_legacy(student, item)
                if legacy is not None:
                    if not legacy["fee_item_id"]:
                        legacy["fee_item_id"] = item.pk
                        stale_legacy[legacy["id"]] = legacy
                    last_for = legacy["due_for"] or legacy["created_at"].date()
                else:
                    # No charge yet for this recurring fee: start the clock
                    # at admission (or today) without back-charging, then let
                    # the loop catch up every cycle up to ``as_of`` (advance
                    # dues for several months/year use the same pass).
                    base = student.admission_date or as_of
                    first_for = base
                    if first_for > as_of:
                        continue
                    stage(student, item, first_for)
                    last_for = first_for
            for due_for in _cycles_overdue(last_for, item.cycle_days, as_of):
                stage(student, item, due_for)

    if stale_legacy:
        StudentFee.objects.bulk_update(
            list(stale_legacy.values()), ["fee_item"], batch_size=500
        )
    if new_rows:
        StudentFee.objects.bulk_create(new_rows, batch_size=500)
    if affected:
        dirty = []
        for pk in affected:
            student = student_by_id[pk]
            student.total_amount = (student.total_amount or 0) + totals.get(
                pk, Decimal(0)
            )
            student.due_amount = (student.total_amount or 0) - (
                student.paid_amount or 0
            )
            dirty.append(student)
        Student.objects.bulk_update(
            dirty, ["total_amount", "due_amount"], batch_size=500
        )
    return {"created": created, "students": len(affected), "rows": preview}
