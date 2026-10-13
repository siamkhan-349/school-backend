# Snapshot a display name onto old per-head charge rows.

from django.db import migrations


def forwards(apps, schema_editor):
    StudentFee = apps.get_model("students", "StudentFee")
    try:
        FeeHead = apps.get_model("finance", "FeeHead")
        labels = {h.key.lower(): h.label for h in FeeHead.objects.all()}
    except Exception:
        labels = {}
    for row in StudentFee.objects.all().iterator():
        if getattr(row, "fee_name", ""):
            continue
        key = str(row.fee_type or "").strip()
        row.fee_name = labels.get(key.lower(), key.replace("-", " ").title() if key else "")
        row.save(update_fields=["fee_name"])


def backwards(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [
        ("students", "0010_remove_studentfee_unique_student_fee_head_and_more"),
        ("finance", "0009_copy_structure_to_feeitems"),
    ]

    operations = [migrations.RunPython(forwards, backwards)]
