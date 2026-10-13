from django.contrib import admin

from .models import Event


@admin.register(Event)
class EventAdmin(admin.ModelAdmin):
    list_display = ("title", "type", "event_date", "publish_date", "audience", "location", "status")
    list_filter = ("type", "audience", "status", "event_date")
    search_fields = ("title", "description")