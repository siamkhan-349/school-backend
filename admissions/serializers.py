"""Row shapes for the admissions API responses.

Function serializers like the website app's: the payloads are small and
flat, a ModelSerializer would only add ceremony around the camelCase
aliasing the frontend already expects.
"""

from core.photos import photo_url


def application_data(row):
    """Full shape for the office review list and detail."""
    unit = row.unit
    return {
        "id": row.pk,
        "applicationNo": row.application_no,
        "name": row.name,
        "gender": row.gender,
        "dateOfBirth": row.date_of_birth.isoformat() if row.date_of_birth else None,
        "bloodGroup": row.blood_group,
        "photo": row.photo,
        "photoUrl": photo_url(row.photo),
        "address": row.address,
        "instituteName": row.institute_name,
        "note": row.note,
        "guardianName": row.guardian_name,
        "guardianPhone": row.guardian_phone,
        "guardianPhone2": row.guardian_phone2,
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
    return {
        "id": row.pk,
        "applicationNo": row.application_no,
        "name": row.name,
        "gender": row.gender,
        "dateOfBirth": row.date_of_birth.isoformat() if row.date_of_birth else None,
        "bloodGroup": row.blood_group,
        "photo": row.photo,
        "photoUrl": photo_url(row.photo),
        "guardianName": row.guardian_name,
        "guardianPhone": row.guardian_phone,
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
