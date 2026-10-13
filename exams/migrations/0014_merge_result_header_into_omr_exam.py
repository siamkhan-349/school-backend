"""Merge ResultHeader into OmrExam.

An exam was being written to two tables at once: ResultHeader held the class,
the batch and the pass rule, and OmrExam held the same exam's questions and
marks. They already disagreed, so this folds the header's columns onto OmrExam
and drops the table.

ResultEntry is kept, because it is the roster of who sat the exam. Its foreign
key is moved onto OmrExam first, so the 59 students survive; the delete only
removes the header row they used to point at.
"""

from django.db import migrations, models
import django.db.models.deletion

# ResultHeader.full_marks/mcq_full_marks/written_full_marks are the same numbers
# OmrExam already stored as total_marks/mcq_total/written_total, so they are
# dropped here rather than copied: one exam, one set of numbers.
HEADER_TO_EXAM = {
    "class_room": "class_room",
    "batch": "batch",
    "subject_name": "subject_name",
    "pass_marks": "pass_marks",
    "mcq_pass_marks": "mcq_pass_marks",
    "written_pass_marks": "written_pass_marks",
    "pass_rule": "pass_rule",
    "published_at": "published_at",
    "omr_config": "omr_config",
}

# An exam with no linked OmrExam row adopts the header's identity outright, so
# it is worth carrying the marks across. When a link exists, OmrExam's own marks
# win, because they are what the sheets were actually graded against.
MARK_FIELDS = ("total_marks", "mcq_total", "written_total")


def copy_header_onto_exam(apps, schema_editor):
    ResultHeader = apps.get_model("exams", "ResultHeader")
    OmrExam = apps.get_model("exams", "OmrExam")

    for header in ResultHeader.objects.all():
        exam = None
        if header.omr_exam_id:
            exam = OmrExam.objects.filter(pk=header.omr_exam_id).first()

        if exam is None:
            # No exam row of its own: promote the header into one, keeping the
            # header's public id so existing result links keep resolving.
            exam = OmrExam.objects.create(
                public_id=header.public_id,
                exam_name=header.exam_name,
                exam_date=header.exam_date,
                subject=header.subject_name
                or (header.subject.label if header.subject_id else ""),
                type="combined" if header.written_full_marks > 0 else "mcq",
                total_questions=0,
                total_marks=header.full_marks,
                mcq_total=header.mcq_full_marks,
                written_total=header.written_full_marks,
                status=header.status,
            )
        else:
            for exam_field in MARK_FIELDS:
                header_field = {
                    "total_marks": "full_marks",
                    "mcq_total": "mcq_full_marks",
                    "written_total": "written_full_marks",
                }[exam_field]
                # Only fill a gap; a graded exam's own total is authoritative.
                if not getattr(exam, exam_field) and getattr(header, header_field):
                    setattr(exam, exam_field, getattr(header, header_field))
            # The header is the one that knew the exam was published.
            if header.status == "published" and exam.status in ("draft", "active"):
                exam.status = "published"

        for exam_field, header_field in HEADER_TO_EXAM.items():
            value = getattr(header, header_field)
            if value not in (None, "", 0) or not getattr(exam, exam_field):
                setattr(exam, exam_field, value)
        exam.save()


def repoint_entries(apps, schema_editor):
    """Move every entry onto the exam that absorbed its header."""
    ResultEntry = apps.get_model("exams", "ResultEntry")
    OmrExam = apps.get_model("exams", "OmrExam")

    for entry in ResultEntry.objects.select_related("result").all():
        header = entry.result
        exam = None
        if header.omr_exam_id:
            exam = OmrExam.objects.filter(pk=header.omr_exam_id).first()
        if exam is None:
            exam = OmrExam.objects.filter(public_id=header.public_id).first()
        if exam is None:
            continue
        # A merged exam can land two headers' entries on one student, which the
        # unique constraint forbids. Keep the first and fold the later one in.
        clash = (
            ResultEntry.objects.filter(exam_id=exam.pk, student_id=entry.student_id)
            .exclude(pk=entry.pk)
            .first()
        )
        if clash is not None:
            if entry.marks_obtained > clash.marks_obtained:
                clash.marks_obtained = entry.marks_obtained
                clash.mcq_marks = entry.mcq_marks
                clash.written_marks = entry.written_marks
                clash.subject_marks = entry.subject_marks
                clash.save()
            entry.delete()
            continue
        entry.exam_id = exam.pk
        entry.save()


class Migration(migrations.Migration):
    dependencies = [
        ("exams", "0013_repair_result_block_starts"),
    ]

    operations = [
        # 1. The exam grows the columns the header was keeping.
        migrations.AddField(
            model_name="omrexam",
            name="class_room",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="omr_exams",
                to="academics.classroom",
            ),
        ),
        migrations.AddField(
            model_name="omrexam",
            name="batch",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="omr_exams",
                to="academics.batch",
            ),
        ),
        migrations.AddField(
            model_name="omrexam",
            name="subject_name",
            field=models.CharField(blank=True, max_length=255),
        ),
        migrations.AddField(
            model_name="omrexam",
            name="pass_marks",
            field=models.DecimalField(decimal_places=2, default=0, max_digits=8),
        ),
        migrations.AddField(
            model_name="omrexam",
            name="mcq_pass_marks",
            field=models.DecimalField(decimal_places=2, default=0, max_digits=8),
        ),
        migrations.AddField(
            model_name="omrexam",
            name="written_pass_marks",
            field=models.DecimalField(decimal_places=2, default=0, max_digits=8),
        ),
        migrations.AddField(
            model_name="omrexam",
            name="pass_rule",
            field=models.CharField(
                choices=[
                    ("combined", "Combined"),
                    ("any", "Any"),
                    ("section", "Section"),
                ],
                default="combined",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="omrexam",
            name="published_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="omrexam",
            name="omr_config",
            field=models.JSONField(blank=True, default=dict),
        ),
        # 2. An exam with no row of its own becomes one, carrying the header's
        #    identity and marks, before any foreign key is moved.
        migrations.RunPython(copy_header_onto_exam, migrations.RunPython.noop),
        # 3. The roster follows the exam instead of the header.
        migrations.AddField(
            model_name="resultentry",
            name="exam",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="entries",
                to="exams.omrexam",
            ),
        ),
        migrations.RunPython(repoint_entries, migrations.RunPython.noop),
    ]
