from django.db import migrations, models


def convert_late_time_to_minutes(apps, schema_editor):
    """The old absolute "late after" clock becomes grace minutes.

    A school with 08:00 start + 08:15 late gets "15 minutes", which now
    follows each class's own start time instead of pinning every class to
    08:15. Rows without both values keep the 0 default (late at the start).
    """
    SystemConfig = apps.get_model("core", "SystemConfig")
    for config in SystemConfig.objects.all():
        late_raw = str(getattr(config, "late_time", "") or "")[:5]
        start_raw = str(getattr(config, "school_start_time", "") or "")[:5]
        if not late_raw or not start_raw:
            continue
        try:
            late_h, late_m = late_raw.split(":")
            start_h, start_m = start_raw.split(":")
            minutes = (int(late_h) * 60 + int(late_m)) - (
                int(start_h) * 60 + int(start_m)
            )
        except (TypeError, ValueError):
            continue
        if minutes < 0:
            continue
        config.late_minutes = minutes
        config.save(update_fields=["late_minutes"])


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0024_remove_scanning_module"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemconfig",
            name="late_minutes",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.RunPython(convert_late_time_to_minutes, migrations.RunPython.noop),
    ]
