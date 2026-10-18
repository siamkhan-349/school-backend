# Generated manually: ExamSubject.subject -> academics.Subject link
# (used by teacher-entry mode for ownership; null on hand-typed rows).

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('academics', '0018_unit_table_rename'),
        ('exams', '0046_exam_department'),
    ]

    operations = [
        migrations.AddField(
            model_name='examsubject',
            name='subject',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='exam_subjects',
                to='academics.subject',
            ),
        ),
    ]
