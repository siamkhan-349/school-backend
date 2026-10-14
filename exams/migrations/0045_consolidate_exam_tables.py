"""Consolidate duplicate exam tables.

Old OMR tables (``exams`` + ``exams_resultentry``) are dropped — legacy data,
no longer used. Live school tables are renamed into their place:

- ``exams_schoolexam`` -> ``exams`` (model SchoolExam -> Exam)
- ``exams_schoolresultentry`` -> ``exams_resultentry`` (model SchoolResultEntry -> ResultEntry)
- ``academics_class_unit`` -> handled in academics 0018 (model Unit table rename)
"""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('exams', '0044_remove_examtemplatesubject_template_and_more'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.DeleteModel(name='ResultEntry'),
                migrations.DeleteModel(name='Exam'),
                migrations.RenameModel(old_name='SchoolExam', new_name='Exam'),
                migrations.RenameModel(old_name='SchoolResultEntry', new_name='ResultEntry'),
                migrations.AlterModelTable(name='exam', table='exams'),
                migrations.AlterModelTable(name='resultentry', table='exams_resultentry'),
            ],
            database_operations=[
                migrations.RunSQL(
                    sql=(
                        'DROP TABLE IF EXISTS "exams_resultentry" CASCADE; '
                        'DROP TABLE IF EXISTS "exams" CASCADE; '
                        'ALTER TABLE "exams_schoolexam" RENAME TO "exams"; '
                        'ALTER TABLE "exams_schoolresultentry" RENAME TO "exams_resultentry";'
                    ),
                    reverse_sql=migrations.RunSQL.noop,
                ),
            ],
        ),
    ]
