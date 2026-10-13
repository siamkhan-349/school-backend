from django.db import migrations


def drop_exam_filter_options(apps, schema_editor):
    """Remove the hand-kept list of exam names.

    These were a second copy of the exam names, kept by hand, and nothing ever
    read them: no page asked for the "exam" category, so an exam added to the
    exam list never appeared here and a name added here never became an exam.
    The two lists could disagree for as long as both existed.

    Where an exam list is filtered, it is filtered from the exam list itself, so
    this category is kept for neither. Removing the rows along with the category
    is the point — a leftover row would keep offering a name that resolves to no
    exam if anything ever asked for the category again.
    """
    FilterOption = apps.get_model("core", "FilterOption")
    deleted, _ = FilterOption.objects.filter(category="exam").delete()
    if deleted:
        print(f"Removed {deleted} stale exam filter option(s).")


def noop(apps, schema_editor):
    """Reversing puts the category back; the names themselves are not restored.

    They were suggestions for exams that were never created, so there is nothing
    to bring back. An admin re-adds the names it actually wants as exams.
    """


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0008_drop_exam_filter_option_category"),
    ]

    operations = [
        migrations.RunPython(drop_exam_filter_options, noop),
    ]