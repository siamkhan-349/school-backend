"""School calendar: weekly holidays + fixed holiday dates.

One reader for every attendance decision: card taps, manual saves and the
close-day job all ask `holiday_on(day)` first, so a Friday (or a dated
break like Eid) can never be recorded as present/absent by any path.
"""

import datetime

WEEKDAY_CODES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _config():
    from core.models import SystemConfig

    return SystemConfig.objects.filter(pk=1).first()


def weekly_holidays():
    cfg = _config()
    raw = getattr(cfg, "weekly_holidays", None) or []
    return {str(d).strip().title()[:3] for d in raw if str(d).strip()} & set(WEEKDAY_CODES)


def holiday_ranges():
    """Cleaned [{"from": date, "to": date, "label": str}] fixed breaks."""
    cfg = _config()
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


def holiday_on(day):
    """Holiday label for ``day`` (date), or "" for a working day."""
    if isinstance(day, datetime.datetime):
        day = day.date()
    code = WEEKDAY_CODES[day.weekday()]
    if code in weekly_holidays():
        return "Weekly holiday"
    for span in holiday_ranges():
        if span["from"] <= day <= span["to"]:
            return span["label"] or "Holiday"
    return ""


def school_times():
    """(start "HH:MM", end "HH:MM") daily timings, blanks when unset."""
    cfg = _config()
    if not cfg:
        return "", ""
    return (cfg.school_start_time or "", cfg.school_end_time or "")


def late_threshold():
    """Tap at/after this is late: explicit late time, else start time."""
    cfg = _config()
    if not cfg:
        return ""
    return cfg.late_time or cfg.school_start_time or ""


def class_times(unit):
    """(start "HH:MM", end "HH:MM") for ``unit`` — the class's own hours when
    set, else the school-wide timings. Each side falls back independently."""
    s_raw, e_raw = school_times()
    if unit is None:
        return s_raw, e_raw
    return (
        unit.start_time.strftime("%H:%M") if unit.start_time else s_raw,
        unit.end_time.strftime("%H:%M") if unit.end_time else e_raw,
    )


def class_late_threshold(unit):
    """Late cutoff for a class: its own start time when set, else the
    school-wide rule (explicit late time, else school start)."""
    if unit is not None and unit.start_time:
        return unit.start_time.strftime("%H:%M")
    return late_threshold()
