from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('academics', '0011_academic_session'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='unit',
            name='session',
        ),
    ]
