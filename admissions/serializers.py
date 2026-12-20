"""Row shapes for the admissions API responses.

Function serializers like the website app's: the payloads are small and
flat (plus the nested profile/extra JSON bags shared with Student), a
ModelSerializer would only add ceremony around the camelCase aliasing
the frontend already expects.
"""

from rest_framework.exceptions import ValidationError

from core.photos import photo_url
from students.frontend_views import (
    clean_student_extra,
    clean_student_profile,
    empty_student_profile,
    resolved_primary_phone,
)


def application_profile(row):
    """The application's normalized Student-profile bag.

    New rows store the nested JSON in ``row.profile``; legacy rows (and rows
    created directly by tooling) only have the flat columns, folded in here
    so every reader sees the same shape. The flat values only fill blanks —
    a stored profile always wins.
    """
    raw = dict(row.profile) if isinstance(row.profile, dict) else {}
    if not raw.get("dateOfBirth") and row.date_of_birth:
        raw["dateOfBirth"] = row.date_of_birth.isoformat()
    if not raw.get("bloodGroup") and row.blood_group:
        raw["bloodGroup"] = row.blood_group
    if not raw.get("presentAddress") and row.address:
        raw["presentAddress"] = row.address
    guardian = (
        dict(raw.get("guardian")) if isinstance(raw.get("guardian"), dict) else {}
    )
    if not guardian.get("name") and row.guardian_name:
        guardian["name"] = row.guardian_name
    if not guardian.get("phone") and row.guardian_phone:
        guardian["phone"] = row.guardian_phone
    if not guardian.get("altPhone") and row.guardian_phone2:
        guardian["altPhone"] = row.guardian_phone2
    raw["guardian"] = guardian
    try:
        profile = clean_student_profile(raw, None)
    except ValidationError:
        # Legacy junk must never break the review list/detail payload.
        profile = empty_student_profile()
    if not profile.get("primaryPhone"):
        slot, _phone = resolved_primary_phone(profile)
        profile["primaryPhone"] = slot
    return profile


def application_extra(row):
    """The application's normalized Student-extra bag (previous institute)."""
    raw = dict(row.extra) if isinstance(row.extra, dict) else {}
    previous = (
        dict(raw.get("previousInstitute"))
        if isinstance(raw.get("previousInstitute"), dict)
        else {}
    )
    if not previous.get("name") and row.institute_name:
        previous["name"] = row.institute_name
    raw["previousInstitute"] = previous
    try:
        return clean_student_extra(raw, None)
    except ValidationError:
        return clean_student_extra({}, None)


def _extra_with_urls(extra):
    """Resolve stored document paths to public URLs for the reviewer UI."""
    out = dict(extra)
    records = []
    for row in extra.get("academicRecords") or []:
        item = dict(row)
        if item.get("document"):
            item["url"] = photo_url(item["document"])
        records.append(item)
    documents = []
    for row in extra.get("documents") or []:
        item = dict(row)
        if item.get("path"):
            item["url"] = photo_url(item["path"])
        documents.append(item)
    out["academicRecords"] = records
    out["documents"] = documents
    return out


def application_data(row):
    """Full shape for the office review list and detail."""
    unit = row.unit
    profile = application_profile(row)
    extra = application_extra(row)
    _slot, primary_phone = resolved_primary_phone(profile)
    guardian = profile["guardian"]
    return {
        "id": row.pk,
        "applicationNo": row.application_no,
        "name": row.name,
        "gender": row.gender,
        "dateOfBirth": profile["dateOfBirth"] or None,
        "bloodGroup": profile["bloodGroup"],
        "photo": row.photo,
        "photoUrl": photo_url(row.photo),
        "address": profile["presentAddress"],
        "instituteName": extra["previousInstitute"]["name"],
        "note": row.note,
        "guardianName": guardian["name"],
        "guardianPhone": primary_phone or row.guardian_phone,
        "guardianPhone2": guardian["altPhone"],
        "profile": profile,
        "extra": _extra_with_urls(extra),
        "classId": unit.public_id if unit else None,
        "classLabel": unit.label if unit else "",
        "departmentId": row.department.public_id if row.department else None,
        "departmentLabel": row.department.label if row.department else "",
        "sectionId": row.section.public_id if row.section else None,
        "sectionLabel": row.section.label if row.section else "",
        "status": row.status,
        "reviewNote": row.review_note,
        "reviewedBy": (
            row.reviewed_by.name or row.reviewed_by.username
            if row.reviewed_by
            else ""
        ),
        "reviewedAt": (
            row.reviewed_at.isoformat(timespec="seconds") if row.reviewed_at else None
        ),
        "convertedStudentId": (
            str(row.converted_student.pk) if row.converted_student else None
        ),
        "isDuplicate": row.is_duplicate,
        "ip": row.ip or "",
        "userAgent": row.user_agent,
        "createdAt": row.created_at.isoformat(timespec="seconds"),
    }


def application_row_data(row):
    """Compact shape for list pages — no audit meta, lighter payload."""
    unit = row.unit
    profile = application_profile(row)
    _slot, primary_phone = resolved_primary_phone(profile)
    return {
        "id": row.pk,
        "applicationNo": row.application_no,
        "name": row.name,
        "gender": row.gender,
        "dateOfBirth": profile["dateOfBirth"] or None,
        "bloodGroup": profile["bloodGroup"],
        "photo": row.photo,
        "photoUrl": photo_url(row.photo),
        "guardianName": profile["guardian"]["name"],
        "guardianPhone": primary_phone or row.guardian_phone,
        "classId": unit.public_id if unit else None,
        "classLabel": unit.label if unit else "",
        "departmentId": row.department.public_id if row.department else None,
        "departmentLabel": row.department.label if row.department else "",
        "sectionId": row.section.public_id if row.section else None,
        "sectionLabel": row.section.label if row.section else "",
        "status": row.status,
        "isDuplicate": row.is_duplicate,
        "createdAt": row.created_at.isoformat(timespec="seconds"),
    }
