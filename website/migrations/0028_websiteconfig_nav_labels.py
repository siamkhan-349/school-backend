from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('website', '0027_trustee'),
    ]

    operations = [
        migrations.AddField(
            model_name='websiteconfig',
            name='nav_labels',
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
