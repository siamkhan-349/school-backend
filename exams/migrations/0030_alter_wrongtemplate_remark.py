"""Store the refusal reason as a code instead of a sentence.

The wording of a reason is a presentation concern, so the column now holds the
number from ``WrongTemplate.Reason`` and the sentence lives with that choice.
Stored rows are rewritten before the column type changes, because a sentence
cannot be read back as a number. A remark that is not one of the five known
sentences is dropped to null rather than guessed at, so no row is turned into a
reason nobody recorded.
"""

from django.db import migrations, models

REASON_BY_TEXT = {
    "Exam not found": 1,
    "Set not filled up": 2,
    "Answer key not filled up for this set": 3,
    "Student not found in this exam's class and batch": 4,
    "Wrong subject: a block has answers for a subject this student does not take": 5,
}
TEXT_BY_REASON = {code: text for text, code in REASON_BY_TEXT.items()}


def to_codes(apps, schema_editor):
    for row in apps.get_model("exams", "WrongTemplate").objects.all().iterator():
        code = REASON_BY_TEXT.get((row.remark or "").strip())
        row.remark = str(code) if code is not None else None
        row.save(update_fields=["remark"])


def to_text(apps, schema_editor):
    for row in apps.get_model("exams", "WrongTemplate").objects.all().iterator():
        row.remark = TEXT_BY_REASON.get(row.remark, "")
        row.save(update_fields=["remark"])


class Migration(migrations.Migration):

    dependencies = [
        ('exams', '0029_alter_exam_id_alter_examtemplate_id_and_more'),
    ]

    operations = [
        migrations.RunPython(to_codes, to_text),
        migrations.AlterField(
            model_name='wrongtemplate',
            name='remark',
            field=models.PositiveSmallIntegerField(blank=True, choices=[(1, 'Exam not found'), (2, 'Set not filled up'), (3, 'Answer key not filled up for this set'), (4, "Student not found in this exam's class and batch"), (5, 'Wrong subject: a block has answers for a subject this student does not take')], null=True),
        ),
    ]
