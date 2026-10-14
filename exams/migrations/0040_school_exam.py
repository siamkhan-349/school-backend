from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('academics', '0011_academic_session'),
        ('exams', '0039_alter_examtemplatesubject_options'),
        ('students', '0006_charge_only_what_was_agreed'),
    ]

    operations = [
        migrations.CreateModel(
            name='SchoolExam',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(auto_now_add=True, db_index=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('name', models.CharField(max_length=255)),
                ('exam_date', models.DateField(db_index=True)),
                ('full_marks', models.DecimalField(decimal_places=2, default=100, max_digits=8)),
                ('pass_marks', models.DecimalField(decimal_places=2, default=33, max_digits=8)),
                ('status', models.CharField(choices=[('draft', 'Draft'), ('active', 'Active'), ('published', 'Published'), ('completed', 'Completed')], db_index=True, default='draft', max_length=20)),
                ('section', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='school_exams', to='academics.section')),
                ('unit', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='school_exams', to='academics.unit')),
            ],
            options={
                'ordering': ('-exam_date', '-pk'),
            },
        ),
        migrations.CreateModel(
            name='SchoolResultEntry',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(auto_now_add=True, db_index=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('student_name', models.CharField(blank=True, max_length=255)),
                ('marks_obtained', models.DecimalField(decimal_places=2, default=0, max_digits=8)),
                ('exam', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='entries', to='exams.schoolexam')),
                ('student', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='school_result_entries', to='students.student')),
            ],
            options={
                'ordering': ('student_name',),
            },
        ),
        migrations.AddConstraint(
            model_name='schoolresultentry',
            constraint=models.UniqueConstraint(fields=('exam', 'student'), name='unique_school_result_entry'),
        ),
    ]
