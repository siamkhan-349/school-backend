"""Rename OmrExam to Exam, and its table to `exams`.

An exam is not defined by how it was marked, so the model and the table are
named for the thing. Django's RenameModel carries the foreign key columns
across with it, so the mark and entry tables follow without a manual rename.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("exams", "0016_drop_result_header_table"),
    ]

    operations = [
        migrations.RenameModel(old_name="OmrExam", new_name="Exam"),
        migrations.AlterModelTable(name="exam", table="exams"),
        migrations.AlterModelOptions(
            name="exam",
            options={"ordering": ("-exam_date",)},
        ),
    ]
