"""Add the extension modules: Teachers & Staff, Accounts, Reports, Users,
Settings, and the Teacher, Accountant and Monitor login panels.

These screens existed before they had a module key — they were part of the
school build itself — so installs already use them. The forward migration
therefore also unions the new keys into the active subscription when one
exists: a locked key here would hide pages the school already uses. A null
list (fresh install, fail open) or an empty list (suspended) is left alone.

The insert is idempotent, and the reverse removes only these keys and rows, so
a rollback cannot take another institute's module with it.
"""

from django.db import migrations

NEW_MODULE_ROWS = [
    {
        "key": "staff",
        "name": "Teachers & Staff",
        "description": "Teacher, staff and employee records — profiles, subjects and photos.",
        "category": "academic",
    },
    {
        "key": "accounts",
        "name": "Accounts & Ledger",
        "description": "School fund income & expense ledger with heads and summaries.",
        "category": "finance",
    },
    {
        "key": "teacher",
        "name": "Teacher Panel",
        "description": "Teacher logins — own dashboard, schedule, leaves, salary & marks.",
        "category": "admin",
    },
    {
        "key": "accountant",
        "name": "Accountant Panel",
        "description": "Finance-staff logins — a scoped admin panel for fees, payroll and accounts.",
        "category": "admin",
    },
    {
        "key": "monitor",
        "name": "Monitor Panel",
        "description": "Live display logins — card-tap arrivals on a screen at the gate.",
        "category": "admin",
    },
    {
        "key": "reports",
        "name": "Reports",
        "description": "Analytics page — dues and pass-rate charts, income vs expense statement.",
        "category": "admin",
    },
    {
        "key": "users",
        "name": "Users",
        "description": "Login management — create and manage teacher, parent and accountant logins.",
        "category": "admin",
    },
    {
        "key": "settings",
        "name": "Settings",
        "description": "School profile — name, address, timings, holidays and preferences.",
        "category": "admin",
    },
]


def _module_keys():
    return [row["key"] for row in NEW_MODULE_ROWS]


def add_extension_modules(apps, schema_editor):
    Module = apps.get_model("core", "Module")
    Subscription = apps.get_model("core", "Subscription")
    for row in NEW_MODULE_ROWS:
        defaults = dict(row)
        defaults.update(
            {
                "base_price": 0,
                "discount_percent": 0,
                "is_mandatory": False,
                "dependencies": [],
                "status": "active",
            }
        )
        Module.objects.update_or_create(key=row["key"], defaults=defaults)
    sub = Subscription.objects.filter(status="active").first()
    if sub and sub.enabled_modules:
        sub.enabled_modules = sorted(set(sub.enabled_modules) | set(_module_keys()))
        sub.save(update_fields=["enabled_modules"])


def remove_extension_modules(apps, schema_editor):
    Module = apps.get_model("core", "Module")
    Subscription = apps.get_model("core", "Subscription")
    Module.objects.filter(key__in=_module_keys()).delete()
    sub = Subscription.objects.filter(status="active").first()
    if sub and sub.enabled_modules:
        sub.enabled_modules = sorted(set(sub.enabled_modules) - set(_module_keys()))
        sub.save(update_fields=["enabled_modules"])


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0022_systemconfig_exam_combined_sitting"),
    ]

    operations = [
        migrations.RunPython(add_extension_modules, remove_extension_modules),
    ]
