from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('website', '0028_websiteconfig_nav_labels'),
    ]

    operations = [
        migrations.AddField(
            model_name='websiteconfig',
            name='footer_sections',
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
