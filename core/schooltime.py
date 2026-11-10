"""The school's wall clock.

Django stores every timestamp in UTC (``USE_TZ = True``, ``TIME_ZONE =
'UTC'``), but the school lives in its own timezone —dapno "today",
class end times, payment dates and the end-of-day close are all decided
in ``SCHOOL_TIME_ZONE`` (default Asia/Dhaka), never in the server's
own timezone. A UTC server would name yesterday between 00:00 and
05:59 local time.

Every "school day" decision must use ``local_today()`` /
``local_now()`` from here instead of ``date.today()`` /
``datetime.now()``.
"""

import zoneinfo

from django.conf import settings


def local_zone():
    """The timezone the school actually lives in (Asia/Dhaka by default).

    Django's TIME_ZONE is UTC because the database stores UTC, but every
    clock the school reads — class times, end-of-day, "today" — is local.
    """
    from django.utils import timezone

    zone = getattr(settings, "SCHOOL_TIME_ZONE", "") or "Asia/Dhaka"
    try:
        return zoneinfo.ZoneInfo(zone)
    except Exception:
        return timezone.get_current_timezone()


def local_now():
    """Naive datetime in the school's local time (tz removed on purpose)."""
    from django.utils import timezone

    return timezone.now().astimezone(local_zone()).replace(tzinfo=None)


def local_today():
    """Today's date in the school's local time."""
    return local_now().date()
