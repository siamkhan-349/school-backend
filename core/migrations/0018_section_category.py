"""FilterOption category "batch" → "section" (data + choices)."""

from django.db import migrations, models


def forwards(apps, schema_editor):
    FilterOption = apps.get_model("core", "FilterOption")
    FilterOption.objects.filter(category="batch").update(category="section")


def backwards(apps, schema_editor):
    FilterOption = apps.get_model("core", "FilterOption")
    FilterOption.objects.filter(category="section").update(category="batch")


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0017_systemconfig_card_cooldown_minutes'),
    ]

    operations = [
        migrations.AlterField(
            model_name='filteroption',
            name='category',
            field=models.CharField(
                choices=[('class', 'Class'), ('section', 'Section'), ('subject', 'Subject'), ('other', 'Other')],
                db_index=True,
                max_length=32,
            ),
        ),
        migrations.RunPython(forwards, backwards),
    ]
