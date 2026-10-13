"""Drop public_id from Exam, OmrMark and ExamTemplate in favour of the pk.

These three tables carried a second, string identifier alongside the auto
primary key, and the API addressed every row by it. The two identifiers now
collapse into one: the pk goes out over the wire and in the URL.

The rewrite has to happen before the columns go, because two references to them
are stored as plain strings inside JSON blobs with no foreign key behind them,
so no schema change would migrate them on its own:

  * OmrMark.answers["exam_id"] holds an exam's public id.
  * Exam.paper_config["template"] holds a template's public id.

Both are rewritten to the numeric pk first, then the columns are removed. A
value that resolves to nothing is left exactly as it was and reported, because
silently blanking a reference would lose a student's sheet.

The forward pass deliberately has no reverse: putting the column back would not
put the string values back into the blobs, so a fake reverse would leave the
database quietly corrupt. Undo by restoring a backup.
"""

from django.db import migrations

# Reported at the end so an unresolvable reference is visible in the migrate
# output instead of quietly becoming an orphan.
UNRESOLVED = []


def _public_id_map(model):
    """{public_id: pk} for every row that has one, built before the drop."""
    return {
        pid: pk
        for pk, pid in model.objects.exclude(public_id=None)
        .exclude(public_id="")
        .values_list("pk", "public_id")
    }


def _resolve(value, mapping, table, field, pk):
    """Swap a stored public id for its pk, leaving anything else alone."""
    if not isinstance(value, str) or not value.strip():
        return None
    key = value.strip()
    # Already a pk: an earlier run of this migration got partway through.
    if key.isdigit():
        return None
    if key in mapping:
        return mapping[key]
    UNRESOLVED.append(f"{table} pk={pk} {field}={key!r}")
    return None


def rewrite_references(apps, schema_editor):
    Exam = apps.get_model("exams", "Exam")
    OmrMark = apps.get_model("exams", "OmrMark")
    ExamTemplate = apps.get_model("exams", "ExamTemplate")

    exam_ids = _public_id_map(Exam)
    template_ids = _public_id_map(ExamTemplate)

    for mark in OmrMark.objects.all().iterator():
        answers = mark.answers or {}
        if not isinstance(answers, dict):
            continue
        replacement = _resolve(
            answers.get("exam_id"), exam_ids, "OmrMark", "answers.exam_id", mark.pk
        )
        if replacement is None:
            continue
        answers["exam_id"] = replacement
        mark.answers = answers
        mark.save(update_fields=["answers"])

    for exam in Exam.objects.all().iterator():
        config = exam.paper_config or {}
        if not isinstance(config, dict):
            continue
        replacement = _resolve(
            config.get("template"),
            template_ids,
            "Exam",
            "paper_config.template",
            exam.pk,
        )
        if replacement is None:
            continue
        config["template"] = replacement
        exam.paper_config = config
        exam.save(update_fields=["paper_config"])

    if UNRESOLVED:
        print(
            f"  exams.0019: {len(UNRESOLVED)} public id reference(s) could not be "
            f"resolved and were left unchanged:"
        )
        for line in UNRESOLVED[:20]:
            print(f"    - {line}")
        if len(UNRESOLVED) > 20:
            print(f"    ... and {len(UNRESOLVED) - 20} more")


class Migration(migrations.Migration):
    dependencies = [
        ("exams", "0018_rename_omrtemplate_examtemplate_and_more"),
    ]

    operations = [
        # 1. Move the JSON-embedded references onto the pk while the column that
        #    gave them meaning still exists.
        migrations.RunPython(rewrite_references, migrations.RunPython.noop),
        # 2. Now nothing reads them, so the columns go.
        migrations.RemoveField(model_name="exam", name="public_id"),
        migrations.RemoveField(model_name="omrmark", name="public_id"),
        migrations.RemoveField(model_name="examtemplate", name="public_id"),
    ]
