"""Staff day close: Payroll's own switch, independent of the student one.

The student side lives in attendance/autoclose.py and closes class rosters by
class end time. Staff attendance is payroll-adjacent data with its own late
rule and its own per-person timing, so its close has its own switch here —
a school may close students automatically while still reviewing teachers by
hand, or the reverse. Nothing in this module reads or writes the student
settings.
"""

import datetime

from .holidays import (
    _minutes_of,
    holiday_on,
    local_now,
    local_today,
    school_end_for_staff,
)
from .models import StaffAttendance


def config():
    from core.models import SystemConfig

    return SystemConfig.objects.filter(pk=1).first()


def staff_auto_close_enabled():
    cfg = config()
    return bool(cfg and getattr(cfg, "staff_auto_close_enabled", False))


def staff_auto_close_minutes():
    cfg = config()
    try:
        return max(0, int(getattr(cfg, "staff_auto_close_minutes", 60) or 0))
    except (TypeError, ValueError):
        return 60


def _staff_roster():
    """(staff_id, staff_type, teacher, employee) for every teacher/employee.

    An Employee that links a Teacher profile is the same person under a
    second row (the salary sheet reads teacher OR staff rows) — its hours
    come from that teacher rather than a timetable an Employee does not
    have. A teacher with an own end time is not closed before it.
    """
    from staff.models import Employee, Teacher

    rows = [
        (teacher.public_id, "teacher", teacher, None)
        for teacher in Teacher.objects.select_related("employee").all()
    ]
    rows.extend(
        (employee.public_id, "employee", employee.teacher, employee)
        for employee in Employee.objects.select_related("teacher").all()
    )
    return rows


def _minutes(hhmm):
    return _minutes_of(hhmm)


def _after(end_hhmm, current_minutes, grace):
    end_minutes = _minutes(end_hhmm)
    if end_minutes is None:
        return False
    return current_minutes >= end_minutes + max(0, int(grace or 0))


def staff_day_is_over(staff_type, teacher, employee, now, grace):
    """True once this person's own end time + grace has passed."""
    end = school_end_for_staff(teacher if teacher is not None else employee)
    if not end:
        return False
    current = now.hour * 60 + now.minute if not isinstance(now, str) else _minutes(now)
    if current is None:
        return False
    return _after(end, current, grace)


def close_staff_day(day, force=False):
    """Stamp missing staff rows for ``day``; returns {absent, holiday}.

    Existing rows are never touched — an entry tap, a manual leave or an
    office-entered late day is somebody's decision. Without ``force``, only
    people whose own end + grace has passed are closed.
    """
    if isinstance(day, str):
        day = datetime.date.fromisoformat(day[:10])
    if day > local_today():
        return {"absent": 0, "holiday": 0}
    label = holiday_on(day)
    same_day = day == local_today()
    now = local_now() if same_day else None
    grace = staff_auto_close_minutes()
    absent = holiday = 0
    for staff_id, staff_type, teacher, employee in _staff_roster():
        if same_day and not force:
            if not staff_day_is_over(staff_type, teacher, employee, now, grace):
                continue
        if StaffAttendance.objects.filter(
            staff_id=staff_id, staff_type=staff_type, date=day
        ).exists():
            continue
        StaffAttendance.objects.create(
            staff_id=staff_id,
            staff_type=staff_type,
            teacher=teacher,
            employee=employee,
            date=day,
            status=(
                StaffAttendance.Status.HOLIDAY
                if label
                else StaffAttendance.Status.ABSENT
            ),
        )
        if label:
            holiday += 1
        else:
            absent += 1
    return {"absent": absent, "holiday": holiday}


def close_pending_staff_days(lookback=7):
    """Lazy trigger for staff — same policy as the student trigger.

    Days before today close silently; today only once the school end + grace
    has passed. Off means an empty result and no writes.
    """
    if not staff_auto_close_enabled():
        return {}
    today = local_today()
    changed = {}
    for back in range(1, max(1, int(lookback)) + 1):
        day = today - datetime.timedelta(days=back)
        result = close_staff_day(day, force=True)
        if result["absent"] or result["holiday"]:
            changed[day.isoformat()] = result
    # Today: each person is judged on their own end time inside close_staff_day.
    result = close_staff_day(today)
    if result["absent"] or result["holiday"]:
        changed[today.isoformat()] = result
    return changed
