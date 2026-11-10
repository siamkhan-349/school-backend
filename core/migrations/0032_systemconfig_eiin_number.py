"""EIIN on the school profile.

One field on SystemConfig, three consumers: the settings page that types it,
the report-card letterhead that prints it, and the public website footer
that reads it from the same row. Blank by default so existing installs keep
their payloads and rendering simply hide it.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0031_systemconfig_staff_auto_close"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemconfig",
            name="eiin_number",
            field=models.CharField(
                blank=True, default="", max_length=32, verbose_name="EIIN"
            ),
        ),
    ]
