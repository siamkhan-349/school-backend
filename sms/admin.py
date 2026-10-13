from django.contrib import admin

from .models import SmsMessage, SmsTemplate


@admin.register(SmsTemplate)
class SmsTemplateAdmin(admin.ModelAdmin):
    list_display = ("name", "type")
    list_filter = ("type",)
    search_fields = ("name",)


@admin.register(SmsMessage)
class SmsMessageAdmin(admin.ModelAdmin):
    list_display = ("phone", "recipient_name", "recipient_type", "template_name", "status", "sent_at")
    list_filter = ("status", "recipient_type", "sent_at")
    search_fields = ("phone", "recipient_name")