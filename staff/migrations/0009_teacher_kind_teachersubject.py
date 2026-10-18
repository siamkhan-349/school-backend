from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('staff', '0008_remove_teacher_tax_percent'),
        # TeacherSubject FK points at academics.subject — without this edge a
        # fresh (test) database can replay staff.0009 before Subject exists.
        ('academics', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='teacher',
            name='kind',
            field=models.CharField(choices=[('teacher', 'Teacher'), ('staff', 'Staff')], db_index=True, default='teacher', max_length=20),
        ),
        migrations.CreateModel(
            name='TeacherSubject',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(auto_now_add=True, db_index=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('public_id', models.CharField(blank=True, db_index=True, max_length=64, null=True, unique=True)),
                ('teacher', models.ForeignKey(on_delete=models.deletion.CASCADE, related_name='subjects', to='staff.teacher')),
                ('subject', models.ForeignKey(on_delete=models.deletion.CASCADE, related_name='teachers', to='academics.subject')),
            ],
            options={
                'ordering': ('subject__label',),
            },
        ),
        migrations.AddConstraint(
            model_name='teachersubject',
            constraint=models.UniqueConstraint(fields=('teacher', 'subject'), name='unique_teacher_subject'),
        ),
    ]
