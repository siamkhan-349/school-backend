from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('staff', '0009_teacher_kind_teachersubject'),
    ]

    operations = [
        migrations.AddField(
            model_name='teacher',
            name='per_day_salary',
            field=models.DecimalField(decimal_places=2, default=0, max_digits=12),
        ),
    ]
