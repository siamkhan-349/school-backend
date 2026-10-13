"""Add the Scanning module.

Scanning is a backend-only capability: it has no screen, it just owns a pair of
endpoints that the module gate should switch on and off. The row has to exist
before the gate can resolve it, because the gate reads the active subscription's
enabled keys, and that is validated against the module table.

The insert is idempotent, and the reverse only removes this row, so a rollback
cannot take another institute's module with it.
"""

from django.db import migrations

MODULE_KEY = "scanning"
MODULE_ROW = {
    "key": MODULE_KEY,
    "name": "Scanning",
    "description": (
        "Backend scanning service. Exposes two API endpoints and has no user "
        "interface: locking the module stops both endpoints, unlocking it lets "
        "them answer."
    ),
    "category": "scanning",
    "base_price": 0,
    "discount_percent": 0,
    "is_mandatory": False,
    "dependencies": [],
    "status": "active",
}


def add_scanning(apps, schema_editor):
    Module = apps.get_model("core", "Module")
    Module.objects.update_or_create(key=MODULE_KEY, defaults=MODULE_ROW)


def remove_scanning(apps, schema_editor):
    Module = apps.get_model("core", "Module")
    Module.objects.filter(key=MODULE_KEY).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0004_mark_mcq_module_active"),
    ]

    operations = [
        migrations.RunPython(add_scanning, remove_scanning),
    ]
