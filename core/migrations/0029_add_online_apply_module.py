"""Add the Online Apply module: public admission applications.

The /apply form and the office review endpoints are a standalone module —
a school can take applications even while its themed website is off — so
the key ships active like the extension modules did: the forward migration
unions the key into the active subscription when one exists (a locked key
would hide a page that has no copy anywhere else). A null list (fresh
install) or an empty list (suspended) is left alone.

The insert is idempotent; the reverse removes the row and key only.
"""

from django.db import migrations

NEW_MODULE_ROW = {
    "key": "online_apply",
    "name": "Online Apply",
    "description": "Apply Online — public admission applications & office review.",
    "category": "admin",
}


def add_online_apply_module(apps, schema_editor):
    Module = apps.get_model("core", "Module")
    Subscription = apps.get_model("core", "Subscription")
    defaults = dict(NEW_MODULE_ROW)
    defaults.update(
        {
            "base_price": 0,
            "discount_percent": 0,
            "is_mandatory": False,
            "dependencies": [],
            "status": "active",
        }
    )
    Module.objects.update_or_create(key=NEW_MODULE_ROW["key"], defaults=defaults)
    sub = Subscription.objects.filter(status="active").first()
    if sub and sub.enabled_modules:
        sub.enabled_modules = sorted(set(sub.enabled_modules) | {NEW_MODULE_ROW["key"]})
        sub.save(update_fields=["enabled_modules"])


def remove_online_apply_module(apps, schema_editor):
    Module = apps.get_model("core", "Module")
    Subscription = apps.get_model("core", "Subscription")
    Module.objects.filter(key=NEW_MODULE_ROW["key"]).delete()
    sub = Subscription.objects.filter(status="active").first()
    if sub and sub.enabled_modules:
        sub.enabled_modules = sorted(
            set(sub.enabled_modules) - {NEW_MODULE_ROW["key"]}
        )
        sub.save(update_fields=["enabled_modules"])


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0028_systemconfig_staff_late_cut_mode_and_more"),
    ]

    operations = [
        migrations.RunPython(add_online_apply_module, remove_online_apply_module),
    ]
