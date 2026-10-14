from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('academics', '0017_alter_section_unit'),
    ]

    operations = [
        migrations.AlterModelTable(
            name='unit',
            table='academics_class',
        ),
    ]
