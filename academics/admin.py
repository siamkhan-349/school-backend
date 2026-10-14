from django.contrib import admin

from .models import Section, Department, Unit, Routine, Subject


@admin.register(Unit)
class UnitAdmin(admin.ModelAdmin):
    list_display = ("label", "public_id")
    search_fields = ("label", "public_id")


@admin.register(Department)
class DepartmentAdmin(admin.ModelAdmin):
    list_display = ("label", "unit", "public_id")
    list_filter = ("unit",)
    search_fields = ("label", "public_id")


@admin.register(Section)
class SectionAdmin(admin.ModelAdmin):
    list_display = ("label", "unit", "public_id")
    list_filter = ("unit",)
    search_fields = ("label", "public_id")


@admin.register(Subject)
class SubjectAdmin(admin.ModelAdmin):
    list_display = ("label", "category", "unit", "department", "amount", "status", "is_active")
    list_filter = ("category", "status", "is_active", "unit", "department")
    search_fields = ("label", "unit_name")


@admin.register(Routine)
class RoutineAdmin(admin.ModelAdmin):
    list_display = ("title", "subject", "unit", "section", "teacher", "day", "start_time", "end_time", "room", "routine_type", "status")
    list_filter = ("day", "routine_type", "status", "unit")
    search_fields = ("title", "subject__label", "teacher__name", "room")