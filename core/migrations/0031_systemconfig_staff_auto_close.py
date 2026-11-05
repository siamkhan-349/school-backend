"""Staff day close: Payroll's own auto-close switch.

Kept separate from 0030 (the student switch) on purpose — the two policies
are independent, and a school may enable one without the other. Both default
off, so existing installs keep marking attendance by hand.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0030_systemconfig_auto_close"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemconfig",
            name="staff_auto_close_enabled",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="systemconfig",
            name="staff_auto_close_minutes",
            field=models.PositiveIntegerField(default=60),
        ),
    ]
