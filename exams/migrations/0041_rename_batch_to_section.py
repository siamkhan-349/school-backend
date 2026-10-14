"""Rename Exam.batch / SchoolExam.batch → section."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('academics', '0016_rename_batch_to_section'),
        ('exams', '0040_school_exam'),
    ]

    operations = [
        migrations.RenameField(
            model_name='exam',
            old_name='batch',
            new_name='section',
        ),
        migrations.RemoveIndex(
            model_name='exam',
            name='idx_omr_exam_class_batch_date',
        ),
        migrations.AddIndex(
            model_name='exam',
            index=models.Index(fields=('unit', 'section', 'exam_date'), name='idx_omr_exam_cls_sec_date'),
        ),
    ]
