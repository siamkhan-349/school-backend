"""Fold the refused-scan table into the marks table.

A refused scan is now a row on ``exams_omrmark`` that carries a
``refused_reason`` and no marks, so the two tables stop being two and the
refused sheet is filed next to the marks it was refused away from. The exam
number and the raw roll the scanner sent are kept on the row beside the
relations, because a refused sheet can name an exam that is gone and a roll that
is not a number, and neither of those can be held by the columns the graded
marks use.

The stored refusals are moved across before the old table is dropped, and the
relations are made optional first so a sheet with no exam or no student has
somewhere to land. Going back puts every refused row on its own table again and
restores both relations as required.
"""

from django.db import migrations, models
import django.db.models.deletion


def to_omrmark(apps, schema_editor):
    """File every refused scan on the marks table, as a row with no marks."""
    Exam = apps.get_model("exams", "Exam")
    WrongTemplate = apps.get_model("exams", "WrongTemplate")
    OmrMark = apps.get_model("exams", "OmrMark")
    for row in WrongTemplate.objects.all().order_by("created_at", "pk").iterator():
        exam = None
        if row.exam_id_value is not None:
            # A refused sheet can name an exam that no longer exists, and a
            # number is stored beside the relation either way, so one that has
            # gone is left without the relation rather than lost.
            exam = Exam.objects.filter(pk=row.exam_id_value).first()
        OmrMark.objects.create(
            exam=exam,
            student=None,
            question_set=(row.set_name or "")[:16],
            roll=None,
            student_name="",
            answer_name=row.answer_name,
            answers=row.payload or {},
            evaluated_by_omr=False,
            refused_reason=row.remark,
            scanned_exam_id=row.exam_id_value,
            scanned_roll=row.roll or "",
            created_at=row.created_at,
            updated_at=row.updated_at,
        )


def to_wrong_template(apps, schema_editor):
    """Give every refused row its own table again, with the old column names."""
    WrongTemplate = apps.get_model("exams", "WrongTemplate")
    OmrMark = apps.get_model("exams", "OmrMark")
    refused = OmrMark.objects.filter(refused_reason__isnull=False)
    for row in refused.order_by("created_at", "pk").iterator():
        WrongTemplate.objects.create(
            exam_id_value=row.scanned_exam_id,
            roll=row.scanned_roll or ("" if row.roll is None else str(row.roll)),
            set_name=row.question_set,
            answer_name=row.answer_name,
            remark=row.refused_reason,
            payload=row.answers or {},
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
    refused.delete()


class Migration(migrations.Migration):

    dependencies = [
        ('exams', '0030_alter_wrongtemplate_remark'),
        ('students', '0003_alter_student_options_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='omrmark',
            name='refused_reason',
            field=models.PositiveSmallIntegerField(blank=True, choices=[(1, 'Exam not found'), (2, 'Set not filled up'), (3, 'Answer key not filled up for this set'), (4, "Student not found in this exam's class and batch"), (5, 'Wrong subject: a block has answers for a subject this student does not take')], null=True),
        ),
        migrations.AddField(
            model_name='omrmark',
            name='scanned_exam_id',
            field=models.BigIntegerField(blank=True, db_index=True, null=True),
        ),
        migrations.AddField(
            model_name='omrmark',
            name='scanned_roll',
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AlterField(
            model_name='omrmark',
            name='exam',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='marks', to='exams.exam'),
        ),
        migrations.AlterField(
            model_name='omrmark',
            name='student',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='omr_marks', to='students.student'),
        ),
        migrations.AddIndex(
            model_name='omrmark',
            index=models.Index(fields=['scanned_exam_id', 'scanned_roll'], name='idx_omr_refused'),
        ),
        migrations.RunPython(to_omrmark, to_wrong_template),
        migrations.DeleteModel(
            name='WrongTemplate',
        ),
    ]
