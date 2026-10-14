"""Rename Batch → Section (school word), preserving every row.

Table academics_batch becomes academics_section; the routine slot FK column
batch_id becomes section_id. Data (10 Section-A rows + all links) survives.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('academics', '0015_routine_date_alter_routine_routine_type'),
    ]

    operations = [
        migrations.RenameModel(
            old_name='Batch',
            new_name='Section',
        ),
        migrations.RenameField(
            model_name='routine',
            old_name='batch',
            new_name='section',
        ),
        migrations.RemoveConstraint(
            model_name='routine',
            name='unique_routine_slot',
        ),
        migrations.AddConstraint(
            model_name='routine',
            constraint=models.UniqueConstraint(
                fields=('unit', 'section', 'room', 'day', 'start_time'),
                name='unique_routine_slot',
            ),
        ),
        migrations.RemoveConstraint(
            model_name='section',
            name='unique_batch_per_unit',
        ),
        migrations.AddConstraint(
            model_name='section',
            constraint=models.UniqueConstraint(
                fields=('unit', 'label'), name='unique_section_per_unit'
            ),
        ),
    ]
