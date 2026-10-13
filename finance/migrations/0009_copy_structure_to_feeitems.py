# Copy the old Class x Head matrix into per-class named FeeItems.
# Monthly/Tuition/Transport repeat (~30 days); everything else is one-time.

from django.db import migrations


RECURRING_KEYS = {"monthly", "tuition", "transport"}


def forwards(apps, schema_editor):
    FeeStructure = apps.get_model("finance", "FeeStructure")
    FeeHead = apps.get_model("finance", "FeeHead")
    FeeItem = apps.get_model("finance", "FeeItem")
    labels = {h.key.lower(): h.label for h in FeeHead.objects.all()}
    seen = set()
    for row in FeeStructure.objects.select_related("unit", "department").all():
        key = str(row.fee_type or "").strip()
        if not key:
            continue
        name = labels.get(key.lower(), key.replace("-", " ").title())
        scope = (
            row.unit_id,
            row.department_id,
            name.strip().lower(),
        )
        if scope in seen:
            continue
        seen.add(scope)
        if FeeItem.objects.filter(
            unit_id=row.unit_id, department_id=row.department_id, name=name
        ).exists():
            continue
        FeeItem.objects.create(
            unit_id=row.unit_id,
            department_id=row.department_id,
            name=name,
            amount=row.amount or 0,
            cycle_days=30 if key.lower() in RECURRING_KEYS else 0,
            is_active=True,
        )


def backwards(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [
        ("finance", "0008_alter_feestructure_fee_type_alter_payment_fee_type_and_more"),
    ]

    operations = [migrations.RunPython(forwards, backwards)]
