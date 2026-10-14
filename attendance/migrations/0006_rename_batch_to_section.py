"""Rename StudentAttendance.batch → section."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('academics', '0016_rename_batch_to_section'),
        ('attendance', '0005_staffattendance_exit_time_and_more'),
    ]

    operations = [
        migrations.RenameField(
            model_name='studentattendance',
            old_name='batch',
            new_name='section',
        ),
        migrations.RemoveConstraint(
            model_name='studentattendance',
            name='unique_student_attendance',
        ),
        migrations.AddConstraint(
            model_name='studentattendance',
            constraint=models.UniqueConstraint(
                fields=('student', 'unit', 'section', 'date'),
                name='unique_student_attendance',
            ),
        ),
        migrations.RemoveIndex(
            model_name='studentattendance',
            name='idx_student_attendance_sheet',
        ),
        migrations.AddIndex(
            model_name='studentattendance',
            index=models.Index(fields=('unit', 'section', 'date'), name='idx_student_attendance_sheet'),
        ),
    ]
