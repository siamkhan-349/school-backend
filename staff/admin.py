from django.contrib import admin

from .models import Employee, Leave, Teacher, TeacherSubject


@admin.register(Teacher)
class TeacherAdmin(admin.ModelAdmin):
    list_display = ("name", "kind", "designation", "phone", "salary_type", "basic_salary", "status")
    list_filter = ("kind", "status", "salary_type")
    search_fields = ("name", "phone", "designation")


@admin.register(Employee)
class EmployeeAdmin(admin.ModelAdmin):
    list_display = ("name", "type", "role", "phone", "salary_type", "basic_salary", "status")
    list_filter = ("type", "role", "status", "salary_type")
    search_fields = ("name", "phone")


@admin.register(Leave)
class LeaveAdmin(admin.ModelAdmin):
    list_display = ("teacher", "type", "start_date", "end_date", "days", "status", "salary_deductible")
    list_filter = ("type", "status", "salary_deductible")
    search_fields = ("teacher__name", "reason")
    date_hierarchy = "start_date"


@admin.register(TeacherSubject)
class TeacherSubjectAdmin(admin.ModelAdmin):
    list_display = ("teacher", "subject")
    search_fields = ("teacher__name", "subject__label")