"""Auto day close: an opt-in switch plus the grace minutes after school end.

Both default OFF / 60 so an existing install keeps the manual-only behaviour
it has today — nobody's attendance numbers change until the super admin turns
the switch on from the Card-punch settings modal.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0029_add_online_apply_module"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemconfig",
            name="auto_close_enabled",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="systemconfig",
            name="auto_close_minutes",
            field=models.PositiveIntegerField(default=60),
        ),
    ]
