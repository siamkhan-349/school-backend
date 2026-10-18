"""One teacher per subject.

Swap the old (teacher, subject) uniqueness for subject-wide uniqueness.
Existing duplicates (same subject, two teachers) are reduced to the
earliest row so the constraint can be added; the dropped rows can be
re-assigned from the teacher page afterwards.
"""

from django.db import migrations, models


def dedupe_subject_teachers(apps, schema_editor):
    TeacherSubject = apps.get_model("staff", "TeacherSubject")
    seen = set()
    for row in TeacherSubject.objects.order_by("id"):
        if row.subject_id in seen:
            row.delete()
        else:
            seen.add(row.subject_id)


class Migration(migrations.Migration):

    dependencies = [
        ("staff", "0011_teacher_card_id"),
    ]

    operations = [
        migrations.RunPython(dedupe_subject_teachers, migrations.RunPython.noop),
        migrations.RemoveConstraint(
            model_name="teachersubject",
            name="unique_teacher_subject",
        ),
        migrations.AddConstraint(
            model_name="teachersubject",
            constraint=models.UniqueConstraint(
                fields=("subject",), name="unique_subject_teacher"
            ),
        ),
    ]
