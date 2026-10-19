from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0026_systemconfig_staff_late_minutes"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemconfig",
            name="staff_own_times",
            field=models.BooleanField(default=False),
        ),
    ]
