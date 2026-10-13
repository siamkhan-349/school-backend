from django.contrib import admin

from .models import StaffAttendance, StudentAttendance


@admin.register(StudentAttendance)
class StudentAttendanceAdmin(admin.ModelAdmin):
    list_display = ("date", "student", "unit", "batch", "status")
    list_filter = ("status", "unit", "batch", "date")
    search_fields = ("student__name", "=student__id")
    date_hierarchy = "date"


@admin.register(StaffAttendance)
class StaffAttendanceAdmin(admin.ModelAdmin):
    list_display = ("date", "staff_id", "staff_type", "status")
    list_filter = ("status", "staff_type", "date")
    search_fields = ("staff_id",)
    date_hierarchy = "date"
