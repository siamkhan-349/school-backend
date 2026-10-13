from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('staff', '0007_teacher_extra_allowance'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='teacher',
            name='tax_percent',
        ),
    ]
