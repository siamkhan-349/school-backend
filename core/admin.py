from django.contrib import admin

from .models import (
    FilterOption,
    Module,
    PaymentMethod,
    SmsBalance,
    Subscription,
    SystemConfig,
)


@admin.register(SystemConfig)
class SystemConfigAdmin(admin.ModelAdmin):
    list_display = ("platform_name", "support_email", "default_seat_limit", "invite_only", "maintenance_mode")


@admin.register(SmsBalance)
class SmsBalanceAdmin(admin.ModelAdmin):
    list_display = ("total", "used", "remaining")


@admin.register(Module)
class ModuleAdmin(admin.ModelAdmin):
    list_display = ("key", "name", "category", "base_price", "discount_percent", "is_mandatory", "status")
    list_filter = ("category", "status", "is_mandatory")
    search_fields = ("key", "name")


@admin.register(Subscription)
class SubscriptionAdmin(admin.ModelAdmin):
    list_display = ("status", "created_at", "updated_at")
    list_filter = ("status",)


@admin.register(FilterOption)
class FilterOptionAdmin(admin.ModelAdmin):
    list_display = ("category", "label", "value", "is_active")
    list_filter = ("category", "is_active")
    search_fields = ("label", "value")


@admin.register(PaymentMethod)
class PaymentMethodAdmin(admin.ModelAdmin):
    list_display = ("label", "type", "account_holder", "enabled", "sort_order")
    list_filter = ("type", "enabled")