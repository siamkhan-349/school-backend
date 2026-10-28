from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('website', '0005_homecontent_hero_mode'),
    ]

    operations = [
        migrations.AddField(
            model_name='aboutcontent',
            name='sections',
            field=models.JSONField(blank=True, default=list),
        ),
    ]
