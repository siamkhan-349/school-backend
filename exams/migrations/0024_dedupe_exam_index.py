from django.db import migrations, models


class Migration(migrations.Migration):
    """Drop the duplicate of the class/batch/date index from the recorded state.

    Renaming `class_room` to `unit` left the migration state holding the index
    twice: once from the original migration and once from the rename. The index
    itself is fine, and is declared on the model, so this only removes the extra
    copy the state had picked up. The database is left alone — there is one
    index there, built on `unit_id, batch_id, exam_date`, which is correct.
    """

    dependencies = [
        ('exams', '0023_exam_total_sets'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[],
            state_operations=[
                # Both the stale copy left over from before `class_room` was
                # renamed and the one the rename added go by the same name, so a
                # single RemoveIndex clears them both — including the live one,
                # which is why it is put straight back below.
                migrations.RemoveIndex(
                    model_name='exam',
                    name='idx_omr_exam_class_batch_date',
                ),
                migrations.AddIndex(
                    model_name='exam',
                    index=models.Index(
                        fields=['unit', 'batch', 'exam_date'],
                        name='idx_omr_exam_class_batch_date',
                    ),
                ),
            ],
        ),
    ]
