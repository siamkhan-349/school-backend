from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('website', '0004_websiteconfig_logo_full_websiteconfig_logo_mode'),
    ]

    operations = [
        migrations.AddField(
            model_name='homecontent',
            name='hero_mode',
            field=models.CharField(default='slider', max_length=10),
        ),
    ]
