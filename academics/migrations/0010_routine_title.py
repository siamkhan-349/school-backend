from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("academics", "0009_routine_extra_teachers"),
    ]

    operations = [
        migrations.AddField(
            model_name="routine",
            name="title",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
    ]
