from django.contrib import admin

from .models import (
    Exam,
    ExamTemplate,
    ExamTemplateSubject,
    OmrMark,
    ResultEntry,
)


class ResultEntryInline(admin.TabularInline):
    model = ResultEntry
    extra = 0


@admin.register(ResultEntry)
class ResultEntryAdmin(admin.ModelAdmin):
    list_display = ("result", "student", "student_name", "marks_obtained", "remarks")
    search_fields = ("student_name", "student__name")


@admin.register(Exam)
class ExamAdmin(admin.ModelAdmin):
    # subject_name, total_marks and the rest of the paper are read off the
    # template, so they are not columns and cannot be filtered or sorted on
    # here; the status and the template are what the exam row itself owns.
    list_display = (
        "exam_name",
        "exam_date",
        "unit",
        "batch",
        "template",
        "total_mcq_marks",
        "total_written_marks",
        "status",
    )
    list_filter = ("status", "template", "unit", "batch", "exam_date")
    search_fields = ("exam_name", "template__name")
    inlines = (ResultEntryInline,)


@admin.register(OmrMark)
class OmrMarkAdmin(admin.ModelAdmin):
    # A row with no refused_reason is a graded mark; one with a reason is a scan
    # that was kept whole because it could not be graded, and it carries no marks
    # at all, so the reason is the column that tells the two apart here.
    list_display = (
        "exam",
        "student",
        "roll",
        "student_name",
        "question_set",
        "marks_obtained",
        "grade",
        "refused_reason",
    )
    list_filter = ("question_set", "evaluated_by_omr", "refused_reason")
    search_fields = ("student_name", "student__name", "scanned_roll")


class ExamTemplateSubjectInline(admin.TabularInline):
    model = ExamTemplateSubject
    extra = 0


@admin.register(ExamTemplate)
class ExamTemplateAdmin(admin.ModelAdmin):
    list_display = ("name", "omr_set", "mode")
    list_filter = ("mode",)
    search_fields = ("name", "omr_set")
    inlines = (ExamTemplateSubjectInline,)