"""Mark the renamed MCQ module as active.

The row this migration was applied to was still flagged `inactive`, which the
platform module API renders as "deprecated" on the super-admin Modules and
Module Management pages. Every other module is `active`, and the MCQ module is a
real sellable product, so flip it. A later, scan-only OMR module will be added as
its own row and can carry whatever status it needs.
"""

from django.db import migrations

MODULE_KEY = "mcq"
ACTIVE = "active"
INACTIVE = "inactive"


def mark_active(apps, schema_editor):
    Module = apps.get_model("core", "Module")
    Module.objects.filter(key=MODULE_KEY, status=INACTIVE).update(status=ACTIVE)


def mark_inactive(apps, schema_editor):
    Module = apps.get_model("core", "Module")
    Module.objects.filter(key=MODULE_KEY, status=ACTIVE).update(status=INACTIVE)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0003_rename_omr_module_to_mcq"),
    ]

    operations = [
        migrations.RunPython(mark_active, mark_inactive),
    ]
