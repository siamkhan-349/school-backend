from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("staff", "0013_alter_leave_type"),
    ]

    operations = [
        migrations.AddField(
            model_name="teacher",
            name="base_time",
            field=models.TimeField(blank=True, null=True),
        ),
    ]
