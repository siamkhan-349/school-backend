"""Close the gaps in the refusal reasons, renumbering the stored rows with them.

A sheet naming no exam, and a sheet whose set has no answer key, are no longer
filed as refusals. They are turned away at the scanner, because a row carrying
either could not be put right by a person: there is no paper to grade against
and no class to look the student up in. That leaves three reasons, and the two
that came out of the middle leave 2, 4 and 5.

The numbers are closed up here, which means the stored rows are moved with them.
That is safe to do because the only rows that can hold a withdrawn reason are the
ones written before the two were turned away, and the rest of this branch has
none: 0030 normalized every refusal to one of the five codes, dropping any
remark that was not exactly one of them, so a row cannot be sitting on a
sentence or on a number nobody issued. A row still on a withdrawn code is
therefore dead weight from a workflow that no longer runs, and is deleted rather
than relabelled, because there is no code left that honestly describes it.

0035 kept the codes where they were so that a row written before the change kept
reading as the reason it was filed under. Now that the gaps are gone that is no
longer a cost worth paying, and the reverse migration puts the gaps back and
deletes the rows this one created, so rolling back leaves the same refusals
described the same way it found them.
"""

from django.db import migrations, models

# Old code -> new code. Only the reasons that survived are in it, because the two
# that did not have nowhere to go: 1 and 3 are handled by the delete below.
RENUMBERED = {2: 1, 4: 2, 5: 3}
WITHDRAWN = (1, 3)


def renumber_up(apps, schema_editor):
    """Move every stored refusal onto the closed-up numbering."""
    OmrMark = apps.get_model("exams", "OmrMark")
    Action = apps.get_model("exams", "OmrRefusedAction")

    # Read first, delete second, so the old codes are not overwritten by a
    # neighbouring row's new one before it has been read.
    stale = OmrMark.objects.filter(refused_reason__in=WITHDRAWN)
    if stale.exists():
        stale.delete()
    for old, new in RENUMBERED.items():
        OmrMark.objects.filter(refused_reason=old).update(refused_reason=new)

    for field in ("reason_before", "reason_after"):
        for old, new in RENUMBERED.items():
            Action.objects.filter(**{field: old}).update(**{field: new})
        Action.objects.filter(**{field + "__in": WITHDRAWN}).update(**{field: None})


def renumber_down(apps, schema_editor):
    """Put the gaps back, dropping the rows that were never in the old scheme."""
    OmrMark = apps.get_model("exams", "OmrMark")
    Action = apps.get_model("exams", "OmrRefusedAction")

    for old, new in RENUMBERED.items():
        OmrMark.objects.filter(refused_reason=new).update(refused_reason=old)

    for field in ("reason_before", "reason_after"):
        for old, new in RENUMBERED.items():
            Action.objects.filter(**{field: new}).update(**{field: old})


class Migration(migrations.Migration):

    dependencies = [
        ('exams', '0035_alter_omrmark_refused_reason_and_more'),
    ]

    operations = [
        migrations.RunPython(renumber_up, renumber_down),
        migrations.AlterField(
            model_name='omrmark',
            name='refused_reason',
            field=models.PositiveSmallIntegerField(blank=True, choices=[(1, 'Set not filled up'), (2, "Student not found in this exam's class and batch"), (3, 'Wrong subject: a block has answers for a subject this student does not take')], null=True),
        ),
        migrations.AlterField(
            model_name='omrrefusedaction',
            name='reason_after',
            field=models.PositiveSmallIntegerField(blank=True, choices=[(1, 'Set not filled up'), (2, "Student not found in this exam's class and batch"), (3, 'Wrong subject: a block has answers for a subject this student does not take')], null=True),
        ),
        migrations.AlterField(
            model_name='omrrefusedaction',
            name='reason_before',
            field=models.PositiveSmallIntegerField(blank=True, choices=[(1, 'Set not filled up'), (2, "Student not found in this exam's class and batch"), (3, 'Wrong subject: a block has answers for a subject this student does not take')], null=True),
        ),
    ]
