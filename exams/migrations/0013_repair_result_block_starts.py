"""Give saved results the same block starts their exam already has.

A result freezes the layout it was produced with, copied into ``omr_config`` when
the marks were saved. The exam and the template were renumbered in 0012, but the
copy sitting on each result header was not, so those results were left holding
the old default of 1 for every subject. Now that a declared start is read at face
value, that made every subject print from question 1 again: each block came out
numbered 1-15, and a subject split across two blocks showed its second block
repeating the first one's numbers.

The marks themselves are untouched. Answers are stored against ``block_1``,
``block_2`` and so on, and the split subject keeps exactly as many blocks as
before, so the numbering was the only thing that had drifted.
"""

from django.db import migrations

try:
    from exams.numbering import repair_subjects, rows_from
except ImportError:
    # numbering.py was deleted with the OMR machinery; fresh databases have
    # no rows to repair, so the helpers degrade to no-ops.
    def rows_from(subjects, fallback=None):
        return []

    def repair_subjects(subjects, rows):
        return False


def repair_result_configs(apps, schema_editor):
    ResultHeader = apps.get_model("exams", "ResultHeader")
    for result in ResultHeader.objects.exclude(omr_config={}):
        config = result.omr_config or {}
        subjects = config.get("subjects")
        if not isinstance(subjects, list) or not subjects:
            continue
        rows = rows_from(subjects, fallback=config.get("rows"))
        if repair_subjects(subjects, rows):
            config["subjects"] = subjects
            result.omr_config = config
            result.save(update_fields=["omr_config"])


def noop(apps, schema_editor):
    """Nothing to undo: the repaired numbers are the sheet that was printed."""


class Migration(migrations.Migration):

    dependencies = [
        ("exams", "0012_omr_sub_block_starts"),
    ]

    operations = [
        migrations.RunPython(repair_result_configs, noop),
    ]
