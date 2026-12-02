"""The canonical platform module catalogue.

One list feeds ``seed_school``, the ``ensure_platform_setup`` repair command and
the tests, so a fresh install and an old install agree on which module keys
exist. The tuple shape is ``(key, name, description, category, is_mandatory)``.

Keep ``core`` first: it is the base set every non-empty subscription carries,
and a fresh subscription is built in this order.

The Vue frontend keeps its own display catalogue (labels, pitches and feature
lists) in ``school_frontend/src/constants/modules.ts``; the keys here and
there must stay in step.
"""

MODULE_CATALOG = [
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

MODULE_KEYS = [key for key, *_ in MODULE_CATALOG]


def module_defaults(row):
    """Model field defaults for one catalogue tuple."""
    key, name, description, category, is_mandatory = row
    return {
        "key": key,
        "name": name,
        "description": description,
        "category": category,
        "is_mandatory": is_mandatory,
        "status": "active",
    }
