from django.db import migrations, models


def merge_allowances(apps, schema_editor):
    Teacher = apps.get_model("staff", "Teacher")
    for t in Teacher.objects.all().only(
        "id", "house_rent", "medical_allowance", "transport_allowance",
        "extra_allowance",
    ):
        try:
            total = (
                float(t.house_rent or 0)
                + float(t.medical_allowance or 0)
                + float(t.transport_allowance or 0)
            )
        except (TypeError, ValueError):
            total = 0
        if total:
            t.extra_allowance = total
            t.save(update_fields=["extra_allowance"])


class Migration(migrations.Migration):

    dependencies = [
        ('staff', '0006_seed_salary_types'),
    ]

    operations = [
        migrations.AddField(
            model_name='teacher',
            name='extra_allowance',
            field=models.DecimalField(decimal_places=2, default=0, max_digits=12),
        ),
        migrations.RunPython(merge_allowances, migrations.RunPython.noop),
        migrations.RemoveField(
            model_name='teacher',
            name='house_rent',
        ),
        migrations.RemoveField(
            model_name='teacher',
            name='medical_allowance',
        ),
        migrations.RemoveField(
            model_name='teacher',
            name='transport_allowance',
        ),
    ]
