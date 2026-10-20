from django.contrib import admin

from .models import ExtraFee, FeeHead, FeeItem, FeeStructure, LedgerHead, LedgerTransaction, Payment, SalaryRecord


@admin.register(ExtraFee)
class ExtraFeeAdmin(admin.ModelAdmin):
    list_display = ("name", "unit", "department", "section", "amount", "status", "due_for", "applied_at")
    list_filter = ("status", "unit")
    search_fields = ("name", "unit__label")


@admin.register(FeeItem)
class FeeItemAdmin(admin.ModelAdmin):
    list_display = ("name", "unit", "department", "amount", "cycle_days", "is_active")
    list_filter = ("is_active", "unit")
    search_fields = ("name", "unit__label")


@admin.register(FeeHead)
class FeeHeadAdmin(admin.ModelAdmin):
    list_display = ("label", "key", "is_active")
    list_filter = ("is_active",)
    search_fields = ("label", "key")


@admin.register(FeeStructure)
class FeeStructureAdmin(admin.ModelAdmin):
    list_display = ("unit", "department", "fee_type", "amount")
    list_filter = ("fee_type", "unit")


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ("receipt_number", "student", "fee_type", "amount", "paid", "due", "status", "payment_date", "collector_name")
    list_filter = ("status", "fee_type", "payment_method", "payment_date")
    search_fields = ("receipt_number", "student__name", "=student__id", "collector_name")
    date_hierarchy = "payment_date"


@admin.register(SalaryRecord)
class SalaryRecordAdmin(admin.ModelAdmin):
    list_display = ("employee", "teacher", "month", "year", "basic", "net_salary", "status", "payment_date")
    list_filter = ("status", "month", "year")
    search_fields = ("employee__name", "teacher__name")


@admin.register(LedgerHead)
class LedgerHeadAdmin(admin.ModelAdmin):
    list_display = ("name", "kind", "is_active")
    list_filter = ("kind", "is_active")
    search_fields = ("name",)


@admin.register(LedgerTransaction)
class LedgerTransactionAdmin(admin.ModelAdmin):
    list_display = ("date", "kind", "head", "amount", "ref_type", "note")
    list_filter = ("kind", "ref_type", "date")
    search_fields = ("head", "note")
    date_hierarchy = "date"
