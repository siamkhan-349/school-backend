from django.db import migrations, models


def _copy_columns_into_json(apps, schema_editor):
    """Move the rarely-queried columns into profile/extra JSON bags."""
    Student = apps.get_model("students", "Student")
    Guardian = apps.get_model("students", "Guardian")
    for student in Student.objects.all().iterator():
        guardian = Guardian.objects.filter(student_id=student.pk).first()
        profile = {
            "dateOfBirth": (
                student.date_of_birth.isoformat() if student.date_of_birth else ""
            ),
            "bloodGroup": student.blood_group or "",
            "nationality": "",
            "presentAddress": student.address or "",
            "permanentAddress": "",
            "father": {"name": "", "occupation": "", "phone": ""},
            "mother": {"name": "", "occupation": "", "phone": ""},
            "guardian": {
                "name": guardian.name if guardian else "",
                "relationship": "",
                "phone": guardian.phone if guardian else "",
                "address": "",
                "altPhone": guardian.phone2 if guardian else "",
            },
            "primaryPhone": "guardian" if (guardian and guardian.phone) else "",
        }
        extra = {
            "schemaVersion": 1,
            "previousInstitute": {
                "name": student.institute_name or "",
                "address": "",
                "lastClass": "",
                "passingYear": "",
                "result": "",
            },
            "academicRecords": [],
            "documents": [],
        }
        Student.objects.filter(pk=student.pk).update(profile=profile, extra=extra)


def _copy_json_back_into_columns(apps, schema_editor):
    """Reverse: restore the old flat columns from the JSON bags."""
    Student = apps.get_model("students", "Student")
    Guardian = apps.get_model("students", "Guardian")
    for student in Student.objects.all().iterator():
        profile = student.profile if isinstance(student.profile, dict) else {}
        extra = student.extra if isinstance(student.extra, dict) else {}
        guardian_json = profile.get("guardian") or {}
        previous = extra.get("previousInstitute") or {}
        dob = str(profile.get("dateOfBirth") or "").strip()
        Student.objects.filter(pk=student.pk).update(
            date_of_birth=dob or None,
            blood_group=str(profile.get("bloodGroup") or "")[:5],
            address=str(profile.get("presentAddress") or ""),
            institute_name=str(previous.get("name") or "")[:255],
        )
        guardian = Guardian.objects.filter(student_id=student.pk).first()
        if guardian is not None:
            Guardian.objects.filter(pk=guardian.pk).update(
                phone2=str(guardian_json.get("altPhone") or "")[:20]
            )


class Migration(migrations.Migration):
    """Store student personal/guardian details and paperwork in JSONB.

    The admission form now collects much more than a handful of columns
    should carry: father/mother names, occupations and phones, shared
    present/permanent addresses, guardian relation/address, nationality,
    previous institute, academic records and uploaded documents. Only the
    searchable/filterable columns stay; the rest ride along in `profile` and
    `extra` (same contract as Teacher.profile / Teacher.extra).
    """

    dependencies = [
        ("students", "0021_remove_student_phone"),
    ]

    operations = [
        migrations.AddField(
            model_name="student",
            name="profile",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="student",
            name="extra",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.RunPython(_copy_columns_into_json, _copy_json_back_into_columns),
        migrations.RemoveField(model_name="student", name="date_of_birth"),
        migrations.RemoveField(model_name="student", name="blood_group"),
        migrations.RemoveField(model_name="student", name="address"),
        migrations.RemoveField(model_name="student", name="institute_name"),
        migrations.RemoveField(model_name="guardian", name="phone2"),
    ]
