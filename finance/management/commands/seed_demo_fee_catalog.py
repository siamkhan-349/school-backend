"""Fill Full Fee Setup with realistic demo rows for every existing scope.

Run:
    python manage.py seed_demo_fee_catalog
    python manage.py seed_demo_fee_catalog --class-id cls_1370496857
    python manage.py seed_demo_fee_catalog --dry-run

The command is idempotent: it updates a matching fee name in the same
class/department/section scope instead of creating a duplicate. It never
deletes existing catalog rows.
"""

import re
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError


EARLY = "early"
PRIMARY = "primary"
MIDDLE = "middle"
SECONDARY = "secondary"


def class_tier(label):
    """Map a class label to a realistic fee band."""
    text = (label or "").strip().lower()
    if "pg" in text or "nursery" in text or text.startswith("kg"):
        return EARLY
    match = re.search(r"\d+", text)
    if not match:
        return PRIMARY
    number = int(match.group())
    if number <= 5:
        return PRIMARY
    if number <= 8:
        return MIDDLE
    return SECONDARY


CLASS_FEES = {
    EARLY: [
        ("Admission Fee", 3000, 0),
        ("Monthly Fee", 1500, 30),
        ("Exam Fee", 500, 0),
        ("Session Fee", 2000, 365),
        ("Library Fee", 300, 365),
        ("Development Fee", 1000, 0),
        ("Tiffin Fee", 800, 30),
    ],
    PRIMARY: [
        ("Admission Fee", 4000, 0),
        ("Monthly Fee", 1800, 30),
        ("Exam Fee", 600, 0),
        ("Session Fee", 2500, 365),
        ("Library Fee", 300, 365),
        ("Development Fee", 1500, 0),
        ("Tiffin Fee", 900, 30),
        ("Computer Fee", 500, 365),
    ],
    MIDDLE: [
        ("Admission Fee", 5000, 0),
        ("Monthly Fee", 2200, 30),
        ("Exam Fee", 700, 0),
        ("Session Fee", 3000, 365),
        ("Library Fee", 400, 365),
        ("Development Fee", 2000, 0),
        ("Lab Fee", 600, 365),
    ],
    SECONDARY: [
        ("Admission Fee", 6000, 0),
        ("Monthly Fee", 2800, 30),
        ("Exam Fee", 900, 0),
        ("Session Fee", 3500, 365),
        ("Library Fee", 500, 365),
        ("Development Fee", 2500, 0),
        ("Lab Fee", 1000, 365),
    ],
}


def monthly_fee(unit_label):
    tier = class_tier(unit_label)
    return next(amount for name, amount, _ in CLASS_FEES[tier] if name == "Monthly Fee")


def section_fees(index, base_monthly):
    """Every section gets its own editable rows, including one override."""
    return [
        ("Monthly Fee", base_monthly + (index % 4) * 100, 30),
        ("Section Development Fee", 300 + index * 100, 0),
        ("Section Activity Fee", 200 + index * 50, 365),
    ]


def department_fees(label, base_monthly):
    """Department rows mirror the usual Science / Commerce / Arts split."""
    text = (label or "").strip().lower()
    if "science" in text:
        return [
            ("Monthly Fee", base_monthly + 200, 30),
            ("Lab Fee", 1200, 365),
            ("Practical Fee", 500, 0),
            ("Department Activity Fee", 300, 365),
        ]
    if "commerce" in text or "business" in text:
        return [
            ("Monthly Fee", base_monthly + 100, 30),
            ("Lab Fee", 800, 365),
            ("Practical Fee", 300, 0),
            ("Department Activity Fee", 300, 365),
        ]
    return [
        ("Monthly Fee", base_monthly + 50, 30),
        ("Lab Fee", 400, 365),
        ("Practical Fee", 200, 0),
        ("Department Activity Fee", 300, 365),
    ]


def combined_fees(base_monthly):
    """Most-specific rows used when a class has both a department and section."""
    return [
        ("Monthly Fee", base_monthly + 300, 30),
        ("Section Lab Fee", 300, 365),
        ("Department Section Fee", 200, 0),
    ]


class Command(BaseCommand):
    help = "Seed realistic demo fees for every class, section, and department."

    def add_arguments(self, parser):
        parser.add_argument(
            "--class-id",
            default="",
            help="Only seed this class public_id (default: every class).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Show what would change without writing rows.",
        )

    def handle(self, *args, **options):
        from academics.models import Unit
        from finance.models import FeeItem

        units = Unit.objects.order_by("sort_order", "id")
        if options["class_id"]:
            units = units.filter(public_id=options["class_id"])
            if not units.exists():
                raise CommandError("Class not found.")

        dry_run = options["dry_run"]
        stats = {"created": 0, "updated": 0, "unchanged": 0}
        scope_counts = {"class": 0, "section": 0, "department": 0, "combined": 0}

        def upsert(unit, department, section, rows):
            for name, amount, cycle_days in rows:
                amount = Decimal(str(amount))
                item = FeeItem.objects.filter(
                    unit=unit,
                    department=department,
                    section=section,
                    name__iexact=name,
                ).first()
                if item is None:
                    if not dry_run:
                        FeeItem.objects.create(
                            unit=unit,
                            department=department,
                            section=section,
                            name=name,
                            amount=amount,
                            cycle_days=cycle_days,
                        )
                    stats["created"] += 1
                    continue

                if (
                    item.name == name
                    and item.amount == amount
                    and item.cycle_days == cycle_days
                    and item.is_active
                ):
                    stats["unchanged"] += 1
                    continue

                if not dry_run:
                    item.name = name
                    item.amount = amount
                    item.cycle_days = cycle_days
                    item.is_active = True
                    item.save(
                        update_fields=[
                            "name",
                            "amount",
                            "cycle_days",
                            "is_active",
                            "updated_at",
                        ]
                    )
                stats["updated"] += 1

        for unit in units:
            base_monthly = monthly_fee(unit.label)
            upsert(unit, None, None, CLASS_FEES[class_tier(unit.label)])
            scope_counts["class"] += 1

            sections = list(unit.sections.order_by("label", "id"))
            for index, section in enumerate(sections):
                upsert(
                    unit,
                    None,
                    section,
                    section_fees(index, base_monthly),
                )
                scope_counts["section"] += 1

            departments = list(unit.departments.order_by("label", "id"))
            for department in departments:
                upsert(
                    unit,
                    department,
                    None,
                    department_fees(department.label, base_monthly),
                )
                scope_counts["department"] += 1

            # Current data has either sections or departments, but the page
            # supports the most-specific combination when both exist.
            for department in departments:
                for index, section in enumerate(sections):
                    upsert(
                        unit,
                        department,
                        section,
                        combined_fees(base_monthly),
                    )
                    scope_counts["combined"] += 1

            self.stdout.write(
                f"  {unit.label}: {len(CLASS_FEES[class_tier(unit.label)])} class, "
                f"{len(sections)} section, {len(departments)} department scope(s)"
            )

        verb = "Would write" if dry_run else "Seed complete"
        self.stdout.write(
            self.style.SUCCESS(
                f"{verb}: {stats['created']} created, {stats['updated']} updated, "
                f"{stats['unchanged']} unchanged."
            )
        )
        self.stdout.write(
            "Scopes: "
            f"{scope_counts['class']} class, {scope_counts['section']} section, "
            f"{scope_counts['department']} department, "
            f"{scope_counts['combined']} department+section."
        )
