from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0012_school_config'),
    ]

    operations = [
        migrations.AddField(
            model_name='systemconfig',
            name='school_start_time',
            field=models.CharField(blank=True, default='', max_length=8),
        ),
        migrations.AddField(
            model_name='systemconfig',
            name='school_end_time',
            field=models.CharField(blank=True, default='', max_length=8),
        ),
    ]
