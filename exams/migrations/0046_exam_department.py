from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('academics', '0018_unit_table_rename'),
        ('exams', '0045_consolidate_exam_tables'),
    ]

    operations = [
        migrations.AddField(
            model_name='exam',
            name='department',
            field=models.ForeignKey(blank=True, db_index=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='school_exams', to='academics.department'),
        ),
    ]
