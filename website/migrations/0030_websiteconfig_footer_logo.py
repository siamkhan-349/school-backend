from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('website', '0029_websiteconfig_footer_sections'),
    ]

    operations = [
        migrations.AddField(
            model_name='websiteconfig',
            name='footer_logo',
            field=models.CharField(blank=True, max_length=255),
        ),
        migrations.AddField(
            model_name='websiteconfig',
            name='footer_logo_full',
            field=models.CharField(blank=True, max_length=255),
        ),
        migrations.AddField(
            model_name='websiteconfig',
            name='use_separate_footer_logo',
            field=models.BooleanField(default=False),
        ),
    ]
