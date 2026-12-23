"""Student ID/Roll rules.

A roll is text now: plain numbers ("10") and alphanumeric IDs ("U-1") both
belong to a school's roster. Blank (or the legacy "0") means "no roll".
"""

from django.db.models import Case, IntegerField, Value, When
from django.db.models.functions import Coalesce, Length

ROLL_MAX_LENGTH = 32
_EXTRA_CHARS = set("-_/ .")


def numeric_roll(value):
    """The integer inside a plain-number roll ("10" -> 10), or None.

    Alphanumeric IDs ("U-1") and anything that is not ASCII digits are skipped
    so auto-numbering never crashes on them. (str.isdigit() is true for
    characters like "²" that int() rejects, hence the isascii guard.)
    """
    text = str(value or "").strip()
    if text.isascii() and text.isdigit():
        return int(text)
    return None


def order_by_roll(queryset, before=(), after=(), roll_field="roll", descending=False):
    """Roster order: plain numbers first in numeric order (2 before 10), then
    alphanumeric IDs like U-1. A CharField's plain ORDER BY would put "10"
    before "2" once rolls became text.
    """
    ids_last = Case(
        When(**{f"{roll_field}__regex": r"^[0-9]+$"}, then=Value(0)),
        default=Value(1),
        output_field=IntegerField(),
    )
    annotated = queryset.annotate(
        _roll_is_id=ids_last,
        _roll_len=Coalesce(Length(roll_field), Value(999)),
    )
    keys = ["_roll_is_id", "_roll_len", roll_field]
    if descending:
        keys = [f"-{key}" for key in keys]
    return annotated.order_by(*before, *keys, *after)


def normalize_roll(value):
    """Return the trimmed roll text, or None for blank.

    Raises ValueError with a user-facing message when the value cannot be a
    roll, so both the API serializer and the spreadsheet import report the
    same reason.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("Invalid roll.")
    text = str(value).strip()
    if not text or text == "0":
        return None
    if len(text) > ROLL_MAX_LENGTH:
        raise ValueError(f"Roll must be at most {ROLL_MAX_LENGTH} characters.")
    if not any(ch.isalnum() for ch in text):
        raise ValueError("Roll must contain at least one letter or number.")
    if any(not (ch.isalnum() or ch in _EXTRA_CHARS) for ch in text):
        raise ValueError("Roll can contain letters, numbers and - _ / . only.")
    return text
