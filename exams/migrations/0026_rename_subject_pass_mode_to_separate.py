from django.db import migrations, models

# `pass_mode` on a template subject answers one question: does this subject
# clear its MCQ half and its written half against their own bars, or is there a
# single bar across both? It was stored as `any` for the first of those, which
# read as "any question in the subject counts" - the opposite of what the code
# meant. The stored value is renamed to `separate` to say what it does, and the
# exam-level rule that used to be reported as `section` is now reported as
# `separate` too, so the paper, the row and the API all use one word.
def rename_any_to_separate(apps, schema_editor):
    ExamTemplateSubject = apps.get_model("exams", "ExamTemplateSubject")
    ExamTemplateSubject.objects.filter(pass_mode="any").update(pass_mode="separate")


def rename_separate_to_any(apps, schema_editor):
    ExamTemplateSubject = apps.get_model("exams", "ExamTemplateSubject")
    ExamTemplateSubject.objects.filter(pass_mode="separate").update(pass_mode="any")


class Migration(migrations.Migration):

    dependencies = [
        ("exams", "0025_exam_paper_total_snapshot"),
    ]

    operations = [
        migrations.AlterField(
            model_name="examtemplatesubject",
            name="pass_mode",
            field=models.CharField(
                choices=[("combined", "Combined"), ("separate", "Separate")],
                default="separate",
                max_length=20,
            ),
        ),
        migrations.RunPython(rename_any_to_separate, rename_separate_to_any),
    ]
