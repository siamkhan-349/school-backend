from django.contrib import admin

from .models import Exam, ExamSubject, ResultEntry


class ExamSubjectInline(admin.TabularInline):
    model = ExamSubject
    extra = 0


@admin.register(Exam)
class ExamAdmin(admin.ModelAdmin):
    list_display = ("name", "exam_date", "unit", "section", "status")
    list_filter = ("status", "unit")
    search_fields = ("name",)
    inlines = (ExamSubjectInline,)
