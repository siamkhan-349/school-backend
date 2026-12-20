"""Which number a message for this student should go to.

Kept apart from the send view because the automatic per-student result mode
resolves numbers too, and two copies of this would be two chances for them to
disagree about who gets texted.
"""

def _as_number(value):
    """The stored number as text.

    Phones travel as strings ('017...') and must stay exactly that: they are
    not numbers. Anything numeric-looking (a JSON number, a float that lost its
    integer shape) is stringified so a client that sent one still works, but
    the text is never re-interpreted — a previous Decimal round-trip dropped
    the leading zero from '01710000080' and turned a number ending in zero
    into scientific notation ('1.71000008E+9'), which is a different phone.
    """

    if value is None or value == "":
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, int):
        return str(value)
    return str(value).strip()


def guardian_phone(student, recipient_type="guardian"):
    """The number to text, and why it was chosen.

    A guardian's own line comes first, then their second number. A school has
    no student panel, so a student has no number of their own to fall back to —
    the guardian carries the contact for every message.

    Read for a student record and for a plain public id, so a caller that only
    has the id does not have to go looking for the student first.

    ``recipient_type`` stays in the signature because older callers pass it;
    every school message is addressed to the guardian line either way.
    """

    if not student:
        return "", ""
    guardian = getattr(student, "guardian", None)
    profile = getattr(student, "profile", None)
    if not isinstance(profile, dict):
        profile = {}
    father = profile.get("father") if isinstance(profile.get("father"), dict) else {}
    mother = profile.get("mother") if isinstance(profile.get("mother"), dict) else {}
    guardian_json = (
        profile.get("guardian") if isinstance(profile.get("guardian"), dict) else {}
    )
    # The ticked primary slot wins; Guardian.phone mirrors it for search and
    # the parent login, and the rest are fallbacks for older/imported rows.
    primary = str(profile.get("primaryPhone") or "").strip().lower()
    slots = {
        "father": father.get("phone", ""),
        "mother": mother.get("phone", ""),
        "guardian": guardian_json.get("phone", ""),
    }
    candidates = []
    if primary in slots:
        candidates.append((primary, slots[primary]))
    candidates += [
        ("guardian", getattr(guardian, "phone", "")),
        ("father", slots["father"]),
        ("mother", slots["mother"]),
        ("guardian", slots["guardian"]),
        ("guardian alt", guardian_json.get("altPhone", "")),
    ]
    for source, value in candidates:
        number = _as_number(value)
        if number:
            return number, source
    return "", ""
