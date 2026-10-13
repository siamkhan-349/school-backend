from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('staff', '0010_teacher_per_day_salary'),
    ]

    operations = [
        migrations.AddField(
            model_name='teacher',
            name='card_id',
            field=models.CharField(blank=True, db_index=True, default='', max_length=64),
        ),
    ]
