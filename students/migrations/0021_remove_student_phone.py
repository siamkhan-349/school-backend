from django.db import migrations


class Migration(migrations.Migration):
    """Drop the student's own phone number.

    The admission/edit forms stopped collecting it long ago and the school has
    no student panel, so every message goes to Guardian.phone / phone2. Keeping
    the column only invited imports and API clients to fill a field nothing
    reads.
    """

    dependencies = [
        ("students", "0020_backfill_student_enrollments"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="student",
            name="phone",
        ),
    ]
