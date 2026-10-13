from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import User


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    ordering = ("username",)
    list_display = ("username", "name", "role", "phone", "status", "is_active", "public_id")
    list_filter = ("role", "status", "is_active", "is_staff")
    search_fields = ("username", "name", "phone", "public_id")
    fieldsets = (
        (None, {"fields": ("username", "password")}),
        (
            "Profile",
            {
                "fields": (
                    "name",
                    "role",
                    "phone",
                    "status",
                    "public_id",
                    "children",
                )
            },
        ),
        (
            "Profile link",
            {"fields": ("profile_content_type", "profile_id")},
        ),
        (
            "Permissions",
            {
                "fields": (
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                    "user_permissions",
                )
            },
        ),
        ("Important dates", {"fields": ("last_login",)}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("username", "password1", "password2"),
            },
        ),
        (
            "Profile",
            {
                "fields": (
                    "name",
                    "role",
                    "phone",
                    "status",
                    "public_id",
                )
            },
        ),
    )