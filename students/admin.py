from django.contrib import admin

from .models import Guardian, Student, StudentSubject


class StudentSubjectInline(admin.TabularInline):
    model = StudentSubject
    extra = 0


@admin.register(Student)
class StudentAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "unit", "section", "department", "roll", "status", "phone", "due_amount")
    list_filter = ("status", "unit", "section", "department", "gender")
    # "=id" makes the id column an exact match: a plain "id" would look for
    # "contains" on an integer, which the database cannot do.
    search_fields = ("=id", "name", "phone")
    inlines = (StudentSubjectInline,)


@admin.register(StudentSubject)
class StudentSubjectAdmin(admin.ModelAdmin):
    list_display = ("student", "subject", "amount")
    list_filter = ("subject",)
    search_fields = ("student__name", "subject__label")


@admin.register(Guardian)
class GuardianAdmin(admin.ModelAdmin):
    list_display = ("name", "student", "phone", "phone2")
    search_fields = ("name", "student__name", "phone")