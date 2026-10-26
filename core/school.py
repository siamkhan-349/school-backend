"""School-frontend compatibility helpers.

The Vue frontend speaks school words (``classId`` / ``sectionId`` /
``sessionId``) while the data layer grew up with coaching words (``unit`` /
``section``). Everything that translates lives here so no view has to repeat it.
"""

from rest_framework.response import Response


def alias_params(params):
    """Copy of query/body params with school keys translated to data keys.

    Accepts a QueryDict or a plain dict and always returns a plain dict.
    School keys never overwrite data keys that are already present.
    """
    if hasattr(params, "dict"):
        data = params.dict()
    elif isinstance(params, dict):
        data = dict(params)
    else:
        data = dict(params)
    if data.get("classId") and not data.get("unitId"):
        data["unitId"] = data["classId"]
    if data.get("sectionId") and not data.get("batchId"):
        data["batchId"] = data["sectionId"]
    return data


def resolve_unit_batch(payload):
    """The (unit, section) a payload names, by either key style.

    Returns ``(unit, section, error)``. ``section`` is None when the class was not
    split (whole class sat / marked together).
    """
    from academics.models import Section, Unit

    data = alias_params(payload)
    unit = Unit.objects.filter(public_id=str(data.get("unitId") or "").strip()).first()
    if not unit:
        return None, None, "Class not found."
    section_id = str(data.get("sectionId") or data.get("batchId") or "").strip()
    if not section_id:
        return unit, None, None
    section = Section.objects.filter(public_id=section_id).first()
    if not section:
        return None, None, "Section not found."
    if section.unit_id != unit.id:
        return None, None, "Section does not belong to this class."
    return unit, section, None


def resolve_unit_section(payload):
    """School-named alias of resolve_unit_batch."""
    return resolve_unit_batch(payload)


def unit_session_id(unit):
    """Kept for response-shape compatibility; classes no longer belong to a
    session, so this is always "" (older clients still read the key)."""
    return ""


def grade_from_marks(marks, full_marks=100):
    """Same scale as the frontend ``gradeFromMarks`` util (BD GPA bands)."""
    try:
        pct = (float(marks or 0) / float(full_marks or 0)) * 100 if float(full_marks or 0) > 0 else 0
    except (TypeError, ValueError):
        pct = 0
    if pct >= 80:
        return "A+"
    if pct >= 70:
        return "A"
    if pct >= 60:
        return "A-"
    if pct >= 50:
        return "B"
    if pct >= 40:
        return "C"
    if pct >= 33:
        return "D"
    return "F"


def paginated_list(view, queryset, serializer_class, message="Success"):
    """``{items, pagination}`` list for the school frontend contract."""
    page = view.paginate_queryset(queryset)
    context = {"request": getattr(view, "request", None)}
    if page is not None:
        return view.get_paginated_response(
            serializer_class(page, many=True, context=context).data
        )
    from core.api import ok

    return ok(
        serializer_class(queryset, many=True, context=context).data,
        message=message,
    )


def error(message, status=400):
    return Response({"success": False, "message": message, "errors": {}}, status=status)
