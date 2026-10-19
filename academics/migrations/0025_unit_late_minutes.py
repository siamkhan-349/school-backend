from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("academics", "0024_routine_teacher_name"),
    ]

    operations = [
        migrations.AddField(
            model_name="unit",
            name="late_minutes",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
    ]
