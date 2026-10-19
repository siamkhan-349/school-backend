from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("staff", "0014_teacher_base_time"),
    ]

    operations = [
        migrations.AddField(
            model_name="teacher",
            name="end_time",
            field=models.TimeField(blank=True, null=True),
        ),
    ]
