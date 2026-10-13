"""Rename the OMR product module to MCQ.

The module that was sold and displayed as "OMR Integration" is now the "MCQ"
module: it covers the MCQ answer key, the answer sheet and the manual answer
entry path. The `key` is unique and is what `Subscription.enabled_modules`
stores, so the row and every subscription array have to move together or the
lock silently stops applying.

The `omr` key itself is intentionally left free: a separate, scan-only OMR
module will claim it later.
"""

from django.db import migrations

OLD_KEY = "omr"
NEW_KEY = "mcq"
NEW_NAME = "MCQ Module"
NEW_DESCRIPTION = (
    "MCQ question answer key, answer sheet, and manual student answer entry "
    "with automatic marks calculation."
)


def rename_module(apps, schema_editor):
    Module = apps.get_model("core", "Module")
    Subscription = apps.get_model("core", "Subscription")

    module = Module.objects.filter(key=OLD_KEY).first()
    if module is None:
        # Someone already ran this, or the row was removed by hand.
        return

    # A stale `mcq` row would violate the unique constraint on key.
    Module.objects.filter(key=NEW_KEY).exclude(pk=module.pk).delete()
    module.key = NEW_KEY
    module.name = NEW_NAME
    module.description = NEW_DESCRIPTION
    module.save(update_fields=["key", "name", "description", "updated_at"])

    for subscription in Subscription.objects.all():
        modules = list(subscription.enabled_modules or [])
        if OLD_KEY not in modules:
            continue
        renamed = ["mcq" if key == OLD_KEY else key for key in modules]
        subscription.enabled_modules = list(dict.fromkeys(renamed))
        subscription.save(update_fields=["enabled_modules", "updated_at"])


def restore_module(apps, schema_editor):
    Module = apps.get_model("core", "Module")
    Subscription = apps.get_model("core", "Subscription")

    for subscription in Subscription.objects.all():
        modules = list(subscription.enabled_modules or [])
        if NEW_KEY not in modules:
            continue
        restored = [OLD_KEY if key == NEW_KEY else key for key in modules]
        subscription.enabled_modules = list(dict.fromkeys(restored))
        subscription.save(update_fields=["enabled_modules", "updated_at"])

    Module.objects.filter(key=NEW_KEY).update(
        key=OLD_KEY, name="OMR Integration", description=""
    )


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0002_filteroption_public_id"),
    ]

    operations = [
        migrations.RunPython(rename_module, restore_module),
    ]
