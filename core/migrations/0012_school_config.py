from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0011_systemconfig_admin_filters_enabled'),
    ]

    operations = [
        migrations.AddField(
            model_name='systemconfig',
            name='school_address',
            field=models.CharField(blank=True, default='', max_length=512),
        ),
        migrations.AddField(
            model_name='systemconfig',
            name='school_phone',
            field=models.CharField(blank=True, default='', max_length=64),
        ),
        migrations.AlterField(
            model_name='systemconfig',
            name='institute_type',
            field=models.CharField(choices=[('coaching', 'Coaching'), ('school', 'School'), ('college', 'College'), ('others', 'Others')], default='school', max_length=20),
        ),
    ]
