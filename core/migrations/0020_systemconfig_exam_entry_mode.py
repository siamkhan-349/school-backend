# Generated manually: SystemConfig.exam_entry_mode (admin | teacher)

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0019_tap_sms_toggles'),
    ]

    operations = [
        migrations.AddField(
            model_name='systemconfig',
            name='exam_entry_mode',
            field=models.CharField(
                choices=[('admin', 'Admin'), ('teacher', 'Teacher')],
                default='admin',
                max_length=20,
            ),
        ),
    ]
