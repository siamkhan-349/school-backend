"""Rename Student.batch → section (academics.Batch already became Section)."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('academics', '0016_rename_batch_to_section'),
        ('students', '0013_student_photo'),
    ]

    operations = [
        migrations.RenameField(
            model_name='student',
            old_name='batch',
            new_name='section',
        ),
        migrations.RemoveConstraint(
            model_name='student',
            name='unique_student_roll',
        ),
        migrations.AddConstraint(
            model_name='student',
            constraint=models.UniqueConstraint(
                fields=('unit', 'section', 'roll'), name='unique_student_roll'
            ),
        ),
        migrations.RemoveIndex(
            model_name='student',
            name='idx_student_class_batch',
        ),
        migrations.AddIndex(
            model_name='student',
            index=models.Index(fields=('unit', 'section'), name='idx_student_class_section'),
        ),
        migrations.AlterModelOptions(
            name='student',
            options={'ordering': ('unit', 'section', 'roll')},
        ),
    ]
