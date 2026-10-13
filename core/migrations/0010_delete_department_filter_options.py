from django.db import migrations


def drop_department_filter_options(apps, schema_editor):
    """Remove the hand-kept department suggestions.

    Department was a second name for something the profile already says: an
    employee's role (Accountant, Admin, Staff) and a teacher's designation
    (Science Teacher, Math Teacher). Keeping a separate department to type meant
    the same fact could be spelled two ways on one profile, and the suggestion
    list invited the wrong spellings of it — English, Humanities, Mathematics
    and Science are subjects, not departments, so picking one recorded a subject
    where a department belonged.

    Removing the field removes the choice with it, so the suggestions go too.
    """
    FilterOption = apps.get_model("core", "FilterOption")
    deleted, _ = FilterOption.objects.filter(category="department").delete()
    if deleted:
        print(f"Removed {deleted} department filter option(s).")


def noop(apps, schema_editor):
    """Reversing restores the category; the spellings are not brought back.

    Half of them were subjects mislabelled as departments, so restoring them
    would put the mistake back rather than undo the removal.
    """


class Migration(migrations.Migration):

    dependencies = [
        ("staff", "0003_remove_department"),
        ("core", "0009_delete_exam_filter_options"),
    ]

    operations = [
        migrations.RunPython(drop_department_filter_options, noop),
    ]