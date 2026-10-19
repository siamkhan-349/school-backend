from django.db import migrations, models


def copy_staff_grace_from_student(apps, schema_editor):
    """Start staff with the same grace students already had.

    The two rules were one shared value until now; copying it forward keeps
    staff late thresholds exactly as they behave today, and the school can
    split them apart from the Payroll card afterwards.
    """
    SystemConfig = apps.get_model("core", "SystemConfig")
    for config in SystemConfig.objects.all():
        config.staff_late_minutes = int(getattr(config, "late_minutes", 0) or 0)
        config.save(update_fields=["staff_late_minutes"])


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0025_systemconfig_late_minutes"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemconfig",
            name="staff_late_minutes",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.RunPython(copy_staff_grace_from_student, migrations.RunPython.noop),
    ]
