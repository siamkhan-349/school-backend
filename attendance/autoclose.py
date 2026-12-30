"""Auto day close — one writer shared by the lazy trigger and the cron command.

The rule: on a working day, once the clock has passed the school end (or a
class's own end) plus the super-admin's grace minutes, every active student
in that class with no attendance row for the day is stamped ``absent``.
A holiday day stamps ``holiday`` instead, never ``absent``.

Two things deliberately never happen here:

* A student who already has a row is left alone — a present punch, a late
  tap or a manual leave is a decision somebody made, and closing the day
  must not overwrite it.
* Nothing closes while the school clock is BEHIND the day (a future date, a
  backfill). Closing "yesterday" after today's end time is fine; closing
  tomorrow is not.

Callers: ``POST /attendance/close-day`` (manual button), the lazy trigger in
``frontend_views.maybe_auto_close`` (any admin screen reading the day) and
``manage.py close_attendance_day --auto`` (a real scheduler).
"""

import datetime
import uuid

from django.utils import timezone

from students.models import Student

from .holidays import (
    class_times,
    holiday_on,
    is_after_close,
    local_now,
    local_today,
)
from .models import StudentAttendance


def config():
    from core.models import SystemConfig

    return SystemConfig.objects.filter(pk=1).first()


def auto_close_enabled(cfg=None):
    cfg = cfg if cfg is not None else config()
    return bool(cfg and getattr(cfg, "auto_close_enabled", False))


def auto_close_minutes(cfg=None):
    cfg = cfg if cfg is not None else config()
    try:
        return max(0, int(getattr(cfg, "auto_close_minutes", 60) or 0))
    except (TypeError, ValueError):
        return 60


def _has_close_time(unit, section, cfg):
    """True when a student's section/class/school has any end time to judge by."""
    _, end = class_times(unit, cfg, section=section)
    return bool(str(end or "")[:5])


def close_day(day, units=None, force=False, cfg=None, student_ids=None):
    """Stamp the missing rows for ``day``; returns ``{absent, holiday}``.

    ``units`` limits the classes (None = every class), and ``student_ids``
    narrows to a section/department scope without closing the rest of the
    class. Each student is judged by their own window: section end override →
    class end → school end. ``force`` skips the end-of-day clock check (the
    manual button, and note-taking for a past day) — it never skips the
    per-student "already has a row" check.
    """
    if isinstance(day, str):
        day = datetime.date.fromisoformat(day[:10])
    cfg = cfg if cfg is not None else config()
    today = local_today()
    if not force and day > today:
        return {"absent": 0, "holiday": 0}
    label = holiday_on(day, config=cfg)
    targets = Student.objects.filter(status="active").select_related("unit", "section")
    if units is not None:
        targets = targets.filter(unit__in=[u.pk for u in units])
    if student_ids is not None:
        targets = targets.filter(pk__in=list(student_ids))
    students = list(targets)
    if not force and students:
        if day == today:
            grace = auto_close_minutes(cfg)
            now = local_now()
            students = [
                student
                for student in students
                if is_after_close(
                    student.unit,
                    now=now,
                    grace=grace,
                    config=cfg,
                    section=student.section,
                )
            ]
        else:
            # A past day is closed once the student's day has any end time;
            # missing both section/class/school end means no window to close.
            students = [
                student
                for student in students
                if _has_close_time(student.unit, student.section, cfg)
            ]
    if not students:
        return {"absent": 0, "holiday": 0}
    existing = set(
        StudentAttendance.objects.filter(date=day).values_list(
            "student_id", flat=True
        )
    )
    now = timezone.now()
    status = (
        StudentAttendance.Status.HOLIDAY
        if label
        else StudentAttendance.Status.ABSENT
    )
    rows = [
        StudentAttendance(
            public_id=f"att_{uuid.uuid4().hex[:10]}",
            student=student,
            unit=student.unit,
            section=student.section,
            date=day,
            status=status,
            created_at=now,
            updated_at=now,
        )
        for student in students
        if student.pk not in existing
    ]
    if rows:
        StudentAttendance.objects.bulk_create(rows, batch_size=500)
    if label:
        return {"absent": 0, "holiday": len(rows)}
    return {"absent": len(rows), "holiday": 0}


def close_pending_days(lookback=7):
    """The lazy trigger: close every day that is over and still open.

    Walks back from today up to ``lookback`` days. Only MULTI-DAY gaps are
    closed silently — today itself is left to the explicit screens (the
    roster and the close-day button), because stamping a whole school absent
    while somebody is looking at today's sheet is a surprise, not a help.

    A holiday inside the window stamps holiday (and costs nothing to write),
    so a school that comes back from a week off finds a clean calendar.
    Returns ``{date: {absent, holiday}}`` for the days that changed.
    """
    cfg = config()
    if not auto_close_enabled(cfg):
        return {}
    today = local_today()
    changed = {}
    # Yesterday and earlier: the clock no longer matters, only the switch.
    for back in range(1, max(1, int(lookback)) + 1):
        day = today - datetime.timedelta(days=back)
        result = close_day(day, force=True, cfg=cfg)
        if result["absent"] or result["holiday"]:
            changed[day.isoformat()] = result
    # Today: close only students whose own section/class/school end + grace
    # has passed, so an early section closes on its own clock while a later
    # section stays open.
    result = close_day(today, cfg=cfg)
    if result["absent"] or result["holiday"]:
        changed[today.isoformat()] = result
    return changed
