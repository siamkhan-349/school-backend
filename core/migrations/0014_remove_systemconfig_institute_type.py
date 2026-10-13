from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0013_systemconfig_school_timing'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='systemconfig',
            name='institute_type',
        ),
    ]
