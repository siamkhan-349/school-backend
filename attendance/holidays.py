"""School calendar: weekly holidays + fixed holiday dates.

One reader for every attendance decision: card taps, manual saves and the
close-day job all ask `holiday_on(day)` first, so a Friday (or a dated
break like Eid) can never be recorded as present/absent by any path.
"""

import datetime

from core.schooltime import local_now, local_today, local_zone  # noqa: F401

WEEKDAY_CODES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _config():
    from core.models import SystemConfig

    return SystemConfig.objects.filter(pk=1).first()


def _weekly_from(cfg):
    raw = getattr(cfg, "weekly_holidays", None) or []
    return {str(d).strip().title()[:3] for d in raw if str(d).strip()} & set(WEEKDAY_CODES)


def weekly_holidays(config=None):
    return _weekly_from(config if config is not None else _config())


def _ranges_from(cfg):
    raw = getattr(cfg, "holiday_dates", None) or []
    out = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        try:
            start = datetime.date.fromisoformat(str(entry.get("from") or "")[:10])
        except ValueError:
            continue
        try:
            end = datetime.date.fromisoformat(str(entry.get("to") or "")[:10])
        except ValueError:
            end = start
        if end < start:
            start, end = end, start
        out.append(
            {"from": start, "to": end, "label": str(entry.get("label") or "").strip()}
        )
    return out


def holiday_ranges(config=None):
    """Cleaned [{"from": date, "to": date, "label": str}] fixed breaks."""
    return _ranges_from(config if config is not None else _config())


def holiday_on(day, config=None):
    """Holiday label for ``day`` (date), or "" for a working day."""
    if isinstance(day, datetime.datetime):
        day = day.date()
    cfg = config if config is not None else _config()
    code = WEEKDAY_CODES[day.weekday()]
    if code in _weekly_from(cfg):
        return "Weekly holiday"
    for span in _ranges_from(cfg):
        if span["from"] <= day <= span["to"]:
            return span["label"] or "Holiday"
    return ""


def school_times(config=None):
    """(start "HH:MM", end "HH:MM") daily timings, blanks when unset."""
    cfg = config if config is not None else _config()
    if not cfg:
        return "", ""
    return (cfg.school_start_time or "", cfg.school_end_time or "")


def _plus_minutes(hhmm, minutes):
    """Shift an "HH:MM" clock string by ``minutes``; "" stays ""."""
    raw = str(hhmm or "")[:5]
    if not raw:
        return ""
    try:
        hour, minute = raw.split(":")
        total = int(hour) * 60 + int(minute) + max(0, int(minutes or 0))
    except (TypeError, ValueError):
        return raw
    total = min(total, 23 * 60 + 59)
    return f"{total // 60:02d}:{total % 60:02d}"


def school_late_minutes(config=None):
    """Student grace minutes after the start before a tap counts late."""
    cfg = config if config is not None else _config()
    if not cfg:
        return 0
    try:
        return max(0, int(getattr(cfg, "late_minutes", 0) or 0))
    except (TypeError, ValueError):
        return 0


def staff_late_minutes(config=None):
    """Staff grace minutes after the start before a tap counts late.

    Separate from the student grace — a teacher's late time does not have to
    match the students'. Configured on the Payroll card (staff attendance
    lives under Payroll).
    """
    cfg = config if config is not None else _config()
    if not cfg:
        return 0
    try:
        return max(0, int(getattr(cfg, "staff_late_minutes", 0) or 0))
    except (TypeError, ValueError):
        return 0


def late_threshold(config=None):
    """Staff tap at/after this is late: school start + the staff grace.

    Minutes, not a clock time — the legacy absolute late_time is read only
    when the school has no start time to measure from.
    """
    cfg = config if config is not None else _config()
    if not cfg:
        return ""
    start = cfg.school_start_time or ""
    if not start:
        return (getattr(cfg, "late_time", "") or "")[:5]
    return _plus_minutes(start, staff_late_minutes(cfg))


def staff_late_threshold(teacher=None, config=None):
    """Staff tap late cutoff: (own base time while per-person timing is on
    and set, else the school start) + the staff grace.

    Teachers can run different shifts; per-person timing is the super-admin's
    opt-in for that, and it stays off until the Payroll card turns it on.
    """
    cfg = config if config is not None else _config()
    own = None
    if teacher is not None and cfg and getattr(cfg, "staff_own_times", False):
        own = getattr(teacher, "base_time", None)
    if own is not None:
        start = own.strftime("%H:%M")
    else:
        start = (cfg.school_start_time or "") if cfg else ""
    if not start:
        return ((getattr(cfg, "late_time", "") or "")[:5]) if cfg else ""
    return _plus_minutes(start, staff_late_minutes(cfg))


def staff_school_end(teacher=None, config=None):
    """Staff exit-window open time: while per-person timing is on and the
    person has an own end time, their exit window opens from there — else
    the school end."""
    cfg = config if config is not None else _config()
    if teacher is not None and cfg and getattr(cfg, "staff_own_times", False):
        own = getattr(teacher, "end_time", None)
        if own is not None:
            return own.strftime("%H:%M")
    _, end = school_times(cfg)
    return end


def school_end_for_staff(person=None, config=None):
    """The end time a staff member is judged by, per-person timing or not.

    Unlike ``staff_school_end`` (which is about the exit *window* and only
    looks at the own time while the super-admin's per-person switch is on),
    the day-close rule always respects a person's own end time when they
    have one: closing someone absent while their own shift is still running
    would be wrong regardless of the timing switch.

    Teachers and employees differ in field name, so both are read.
    """
    own = None
    if person is not None:
        own = getattr(person, "end_time", None) or getattr(
            person, "duty_end_time", None
        )
    if own is not None:
        try:
            return own.strftime("%H:%M")
        except AttributeError:
            raw = str(own)[:5]
            if raw:
                return raw
    _, end = school_times(config)
    return end


def class_times(unit, config=None, section=None):
    """(start "HH:MM", end "HH:MM") for a class or one of its sections.

    Resolution order per side: section override → class hours → school-wide
    timings. A class with no sections (or a section with no override) uses the
    class's hours exactly as before, so class-level timing stays the fallback.
    """
    s_raw, e_raw = school_times(config)
    if section is not None:
        unit = unit if unit is not None else getattr(section, "unit", None)
    start = (
        unit.start_time.strftime("%H:%M")
        if unit is not None and unit.start_time
        else s_raw
    )
    end = (
        unit.end_time.strftime("%H:%M")
        if unit is not None and unit.end_time
        else e_raw
    )
    if section is not None:
        if getattr(section, "start_time", None):
            start = section.start_time.strftime("%H:%M")
        if getattr(section, "end_time", None):
            end = section.end_time.strftime("%H:%M")
    return start, end


def class_late_threshold(unit, config=None, section=None):
    """Late cutoff for a class/section: (section start, else class start,
    else school start) plus (section grace, else class grace, else school
    grace)."""
    cfg = config if config is not None else _config()
    if section is not None:
        unit = unit if unit is not None else getattr(section, "unit", None)
    if section is not None and getattr(section, "start_time", None):
        start = section.start_time.strftime("%H:%M")
    elif unit is not None and unit.start_time:
        start = unit.start_time.strftime("%H:%M")
    else:
        start = (cfg.school_start_time or "") if cfg else ""
    if section is not None and getattr(section, "late_minutes", None) is not None:
        minutes = section.late_minutes
    elif unit is not None and getattr(unit, "late_minutes", None) is not None:
        minutes = unit.late_minutes
    else:
        try:
            minutes = max(0, int(getattr(cfg, "late_minutes", 0) or 0)) if cfg else 0
        except (TypeError, ValueError):
            minutes = 0
    if not start:
        return ((getattr(cfg, "late_time", "") or "")[:5]) if cfg else ""
    return _plus_minutes(start, minutes)


def _minutes_of(hhmm):
    """\"HH:MM\" -> minutes since midnight, or None when it is not a time."""
    raw = str(hhmm or "")[:5]
    try:
        hour, minute = raw.split(":")
        total = int(hour) * 60 + int(minute)
    except (TypeError, ValueError):
        return None
    return total if 0 <= total < 24 * 60 else None


def is_after_close(unit=None, now=None, grace=0, config=None, section=None):
    """True once ``unit``'s day is over: its end time (or the section's own
    end, else the school end) plus ``grace`` minutes has passed.

    Reads the clock in the school's local time, NOT Django's UTC — a school
    that ends at 14:00 must close at 14:00+grace local, not six hours off.
    A class with no end time (and a blank school end) never closes: with no
    window there is nothing to measure from.
    """
    _, end = class_times(unit, config, section=section)
    end_minutes = _minutes_of(end)
    if end_minutes is None:
        return False
    clock = now or local_now()
    # now: naive school-local datetime; "HH:MM" string also accepted.
    if isinstance(clock, str):
        current = _minutes_of(clock)
        if current is None:
            return False
    else:
        current = clock.hour * 60 + clock.minute
    return current >= end_minutes + max(0, int(grace or 0))

