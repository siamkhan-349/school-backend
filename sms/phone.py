"""Which number a message for this student should go to.

Kept apart from the send view because the automatic per-student result mode
resolves numbers too, and two copies of this would be two chances for them to
disagree about who gets texted.
"""

from decimal import Decimal, InvalidOperation


def _as_number(value):
    """Numbers are stored as decimals but travel as whatever JSON made of them."""

    if value is None or value == "":
        return ""
    try:
        return str(Decimal(str(value)).normalize())
    except (InvalidOperation, TypeError, ValueError):
        return ""


def guardian_phone(student, recipient_type="guardian"):
    """The number to text, and why it was chosen.

    A guardian's own line comes first, then their second number, then the
    student's own. The second guardian number sits above the student's on
    purpose: a guardian whose primary line is blank should not quietly have the
    message sent to the child instead, so a line that belongs to the parent is
    preferred over one that does not.

    Read for a student record and for a plain public id, so a caller that only
    has the id does not have to go looking for the student first.
    """

    if not student:
        return "", ""
    guardian = getattr(student, "guardian", None)
    if recipient_type == "student":
        candidates = [("student", student.phone)]
    else:
        candidates = [
            ("guardian", getattr(guardian, "phone", "")),
            ("guardian 2nd", getattr(guardian, "phone2", "")),
            ("student", student.phone),
        ]
    for source, value in candidates:
        number = _as_number(value)
        if number:
            return number, source
    return "", ""
