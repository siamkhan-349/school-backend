"""Bring every install up to the full module catalogue and give it a subscription.

The base catalogue (core, attendance, routine, exam_result, payment, payroll,
notice, parent, website) only ever came from ``seed_school``, so an install
seeded before a module existed — or never seeded at all — can have fewer module
rows than the Vue catalog. That is invisible on ``GET /school/modules`` (it fails
open with whatever rows exist) but breaks locking two ways:

* a key missing from ``core_module`` is dropped from a ``PUT
  /coaching/modules`` payload, so toggling it looks like a no-op;
* with no active ``core_subscription`` row, the same PUT answers
  ``No active subscription found``.

This migration inserts the missing catalogue rows and, when there is no active
subscription, creates one seeded with every key — the same "everything on"
state the read path already reports. An existing subscription's list is left
untouched so locks the super admin made survive the upgrade.
"""

from django.db import migrations

MODULE_ROWS = [
    ("core", "Core", "Platform shell, students, academic setup & SMS", "admin", True),
    ("attendance", "Attendance", "Student attendance", "academic", False),
    ("routine", "Routine", "Weekly class timetable", "academic", False),
    (
        "exam_result",
        "Exam & Result",
        "Exams, marks, merit, report cards",
        "academic",
        False,
    ),
    (
        "staff",
        "Teachers & Staff",
        "Teacher, staff & employee records",
        "academic",
        False,
    ),
    ("payment", "Fees & Payments", "Fee collection, dues, receipts", "finance", False),
    (
        "payroll",
        "Payroll",
        "Staff attendance, salary sheets, leave approval",
        "finance",
        False,
    ),
    (
        "accounts",
        "Accounts & Ledger",
        "School fund income & expense ledger",
        "finance",
        False,
    ),
    ("notice", "Notice & Events", "News, events, notices", "communication", False),
    (
        "teacher",
        "Teacher Panel",
        "Teacher logins — schedule, salary & marks",
        "admin",
        False,
    ),
    (
        "accountant",
        "Accountant Panel",
        "Finance-staff logins — scoped admin panel",
        "admin",
        False,
    ),
    (
        "monitor",
        "Monitor Panel",
        "Live display logins — card-tap screen",
        "admin",
        False,
    ),
    ("parent", "Parent Portal", "Guardian + student panels", "admin", False),
    (
        "reports",
        "Reports",
        "Analytics — dues, pass rate, income vs expense",
        "admin",
        False,
    ),
    (
        "users",
        "Users",
        "Login management — create & manage accounts",
        "admin",
        False,
    ),
    (
        "settings",
        "Settings",
        "School profile, holidays & preferences",
        "admin",
        False,
    ),
    (
        "website",
        "Website",
        "Public school website — pages, themes & contact",
        "communication",
        False,
    ),
    (
        "online_apply",
        "Online Apply",
        "Apply Online — public admission applications & office review",
        "admin",
        False,
    ),
]


def sync_catalogue(apps, schema_editor):
    Module = apps.get_model("core", "Module")
    Subscription = apps.get_model("core", "Subscription")
    for key, name, description, category, is_mandatory in MODULE_ROWS:
        Module.objects.update_or_create(
            key=key,
            defaults={
                "name": name,
                "description": description,
                "category": category,
                "is_mandatory": is_mandatory,
                "base_price": 0,
                "discount_percent": 0,
                "dependencies": [],
                "status": "active",
            },
        )

    if Subscription.objects.filter(status="active").exists():
        return
    Subscription.objects.create(
        status="active",
        enabled_modules=[row[0] for row in MODULE_ROWS],
    )


def unsync_catalogue(apps, schema_editor):
    """Leave catalogue rows alone — other installs may depend on them.

    The subscription created here is also left: an empty list is a meaningful
    "suspended" state, and deleting the row would flip reads back to fail-open.
    """


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0032_systemconfig_eiin_number"),
    ]

    operations = [
        migrations.RunPython(sync_catalogue, unsync_catalogue),
    ]
