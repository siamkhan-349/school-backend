import uuid

from django.db import migrations


def backfill_current_session(apps, schema_editor):
    """Give every existing student a row in the current session.

    Before this feature the session table was decorative, so there is no
    older history to recover. The current class/section/roll is the best
    snapshot available and becomes the first real enrollment row.
    """
    AcademicSession = apps.get_model("academics", "AcademicSession")
    Student = apps.get_model("students", "Student")
    StudentEnrollment = apps.get_model("students", "StudentEnrollment")

    session = AcademicSession.objects.filter(is_current=True).first()
    if session is None:
        session = (
            AcademicSession.objects.exclude(start_date__isnull=True)
            .order_by("-start_date", "-pk")
            .first()
            or AcademicSession.objects.order_by("-pk").first()
        )
    if session is None:
        return

    for student in Student.objects.all().iterator():
        existing = StudentEnrollment.objects.filter(
            student_id=student.pk, session_id=session.pk
        ).first()
        status = "active"
        if student.status == "left":
            status = "left"
        elif student.status == "completed":
            status = "completed"
        values = {
            "unit_id": student.unit_id,
            "section_id": student.section_id,
            "department_id": student.department_id,
            "roll": student.roll,
            "status": status,
            "start_date": student.admission_date or session.start_date,
        }
        if existing is None:
            StudentEnrollment.objects.create(
                public_id=f"enr_{uuid.uuid4().hex[:10]}",
                student_id=student.pk,
                session_id=session.pk,
                **values,
            )
        else:
            for field, value in values.items():
                setattr(existing, field, value)
            existing.save()


class Migration(migrations.Migration):

    dependencies = [
        ("students", "0019_studentenrollment"),
    ]

    operations = [
        migrations.RunPython(backfill_current_session, migrations.RunPython.noop),
    ]
