from django.db import migrations, models

# The mark totals every existing exam was graded against, worked out from the
# template it points at, so the snapshot starts out with the values it would
# have been given when the exam was created.
#
# An exam with no template never had a paper to total, so it keeps the zero it
# was given by the field default rather than being invented one here.
def copy_totals_from_template(apps, schema_editor):
    Exam = apps.get_model("exams", "Exam")
    for exam in Exam.objects.exclude(template_id=None).select_related("template"):
        subjects = list(exam.template.subjects.all())
        exam.total_mcq_marks = sum(
            s.per_mcq_marks * s.total_questions for s in subjects
        )
        exam.total_written_marks = sum(s.written_full_marks for s in subjects)
        exam.save(update_fields=["total_mcq_marks", "total_written_marks"])


def restore_derived_totals(apps, schema_editor):
    """Nothing to put back: the previous values were read off the template,
    which is still there and still what these columns are seeded from."""


class Migration(migrations.Migration):

    dependencies = [
        ("exams", "0024_dedupe_exam_index"),
    ]

    operations = [
        migrations.AddField(
            model_name="exam",
            name="total_mcq_marks",
            field=models.DecimalField(default=0, decimal_places=2, max_digits=8),
        ),
        migrations.AddField(
            model_name="exam",
            name="total_written_marks",
            field=models.DecimalField(default=0, decimal_places=2, max_digits=8),
        ),
        migrations.RunPython(copy_totals_from_template, restore_derived_totals),
    ]
