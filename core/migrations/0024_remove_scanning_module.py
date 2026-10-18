"""Remove the Scanning module row.

Scanning never came over from the coaching backend: the school product has no
scanner, no scanning screens and no scanning endpoints, so nothing could ever
resolve the key. The row and its category choice both go; the reverse restores
exactly what this migration removed.

A subscription that still lists the key gets it stripped forward. The reverse
does not re-add it — there is no way to know which subscriptions carried it,
and the key is inert once nothing resolves it.
"""

from django.db import migrations, models

MODULE_KEY = "scanning"
MODULE_ROW = {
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


def remove_scanning(apps, schema_editor):
    Module = apps.get_model("core", "Module")
    Subscription = apps.get_model("core", "Subscription")
    Module.objects.filter(key=MODULE_KEY).delete()
    for sub in Subscription.objects.all():
        if sub.enabled_modules and MODULE_KEY in sub.enabled_modules:
            sub.enabled_modules = [k for k in sub.enabled_modules if k != MODULE_KEY]
            sub.save(update_fields=["enabled_modules"])


def restore_scanning(apps, schema_editor):
    Module = apps.get_model("core", "Module")
    Module.objects.update_or_create(key=MODULE_KEY, defaults=dict(MODULE_ROW))


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0023_add_extension_modules"),
    ]

    operations = [
        migrations.RunPython(remove_scanning, restore_scanning),
        migrations.AlterField(
            model_name="module",
            name="category",
            field=models.CharField(
                choices=[
                    ("academic", "Academic"),
                    ("admin", "Admin"),
                    ("finance", "Finance"),
                    ("communication", "Communication"),
                ],
                default="academic",
                max_length=32,
            ),
        ),
    ]
