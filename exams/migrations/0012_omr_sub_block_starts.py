"""Give a split subject an explicit starting number for each of its sub-blocks.

Until now a subject's starting number was stored as 1 by default and read as
"no opinion", so the sheet quietly numbered itself straight through. That made
the field useless: whatever an admin typed was either ignored or indistinguishable
from the default. A block's start is now whatever was typed, and a subject with
more questions than the template's ``rows`` gets an extra block that declares
its own start.

Two things have to change:

* ``starting_number`` defaults to 0, which is the real "unset" marker and lets a
  block carry on from the one above it.
* Every subject that was sitting on the old default of 1 gets its real position
  written down, so the sheet keeps the numbering it is already printed with. A
  subject with a start an admin genuinely chose is left alone.

The planning itself lives in :mod:`exams.numbering` so this and the result repair
that follows it cannot come out with different numbering.
"""

from django.db import migrations, models

try:
    from exams.numbering import as_int as _as_int
    from exams.numbering import plan_numbering, repair_subjects, rows_from
except ImportError:
    # numbering.py was deleted with the OMR machinery; fresh databases have
    # no templates to repair, so the helpers degrade to no-ops.
    def _as_int(value, default=0):
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    def plan_numbering(subjects, rows):
        return [(None, []) for _ in subjects]

    def repair_subjects(subjects, rows):
        return False

    def rows_from(subjects, fallback=None):
        return []


def repair_templates(apps, schema_editor):
    """Write each template subject's real position down."""
    OmrTemplate = apps.get_model("exams", "OmrTemplate")
    for template in OmrTemplate.objects.all().prefetch_related("subjects"):
        subjects = [
            {"totalQuestions": s.total_questions, "startingNumber": s.starting_number}
            for s in template.subjects.all()
        ]
        plan = plan_numbering(subjects, _as_int(template.rows))
        for subject, (start, sub_starts) in zip(template.subjects.all(), plan):
            if start is None:
                continue
            subject.starting_number = start
            subject.sub_block_starts = sub_starts
            subject.save(update_fields=["starting_number", "sub_block_starts"])


def repair_exam_snapshots(apps, schema_editor):
    """Do the same for exams, which froze their layout when they were created.

    An exam keeps its geometry inside the ``subjects`` JSON rather than in a
    column of its own, so the block height is read off its subjects.
    """
    OmrExam = apps.get_model("exams", "OmrExam")
    for exam in OmrExam.objects.all():
        subjects = exam.subjects
        if not isinstance(subjects, list) or not subjects:
            continue
        if repair_subjects(subjects, rows_from(subjects)):
            exam.subjects = subjects
            exam.save(update_fields=["subjects"])


def noop(apps, schema_editor):
    """Nothing to undo: the repaired numbers are the sheet that was printed."""


class Migration(migrations.Migration):

    dependencies = [
        ("exams", "0011_backfill_omr_blocks"),
    ]

    operations = [
        migrations.AddField(
            model_name="omrtemplatesubject",
            name="sub_block_starts",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AlterField(
            model_name="omrtemplatesubject",
            name="starting_number",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.RunPython(repair_templates, noop),
        migrations.RunPython(repair_exam_snapshots, noop),
    ]
