"""Bootstrap a fresh school install: modules, subscription, config, users.

Run after migrate on an empty database:
    python manage.py seed_school

Idempotent — safe to re-run. Never touches academic/finance data.
"""

from django.core.management.base import BaseCommand

from core.module_catalog import MODULE_CATALOG as MODULES
from core.module_catalog import MODULE_KEYS


class Command(BaseCommand):
    help = "Seed school platform data (modules, subscription, config, demo logins)."

    def handle(self, *args, **options):
        from academics.models import Department, Subject, Unit
        from accounts.models import User
        from core.models import Module, Subscription, SystemConfig
        from finance.models import FeeHead
        from sms.models import SmsBalance

        for key, name, desc, category, mandatory in MODULES:
            Module.objects.update_or_create(
                key=key,
                defaults={
                    "name": name,
                    "description": desc,
                    "category": category,
                    "is_mandatory": mandatory,
                    "status": "active",
                },
            )
        keys = list(MODULE_KEYS)

        if Subscription.objects.filter(status="active").first() is None:
            # No subscription yet: the read path already fails open (every
            # catalog key counts as enabled), so store that same state as the
            # starting entitlement list. From here the super admin's locks can
            # actually be written.
            Subscription.objects.create(status="active", enabled_modules=keys)
        # An existing subscription is deliberately left alone. Re-unioning the
        # whole catalog here used to switch locked modules back on every time
        # this command ran on a live box — the super admin's locks would not
        # survive a re-seed/deploy. New catalog keys are add-ons the super
        # admin enables from the Modules page.

        SystemConfig.objects.update_or_create(
            pk=1,
            defaults={"platform_name": "School Management"},
        )
        SmsBalance.objects.update_or_create(pk=1, defaults={"total": 1000, "used": 0})

        # Classes One..Ten, defined once and shared by every session.
        # Class 9 and 10 split into departments (Science / Arts / Commerce).
        # NOTE: Unit does not auto-generate public_id (unlike Section), so the
        # seed assigns deterministic ids; rows left with a blank id by older
        # writes get repaired here instead of violating the unique key.
        for n in range(1, 11):
            label = f"Class {n}"
            unit = Unit.objects.filter(label=label).first()
            if unit is None:
                unit = Unit.objects.filter(label__iexact=label).first()
            if unit is None:
                unit = Unit(label=label)
            changed = False
            if not unit.public_id:
                candidate = f"cls_{n}"
                taken = Unit.objects.filter(public_id=candidate).exclude(pk=unit.pk).exists()
                unit.public_id = candidate if not taken else f"cls_{n}_{unit.pk or 'x'}"
                changed = True
            if n in (9, 10) and not unit.has_departments:
                unit.has_departments = True
                changed = True
            if changed or unit.pk is None:
                unit.save()
        for label in ("Class 9", "Class 10"):
            unit = Unit.objects.filter(label=label).first()
            if not unit:
                continue
            for dep in ("Science", "Arts", "Commerce"):
                Department.objects.get_or_create(unit=unit, label=dep)

        self._seed_subjects()

        # Default fee heads — the school renames/extends these in Academic Setup.
        for key, label in (
            ("admission", "Admission"),
            ("monthly", "Monthly"),
            ("tuition", "Tuition"),
            ("exam", "Exam"),
            ("transport", "Transport"),
            ("lab", "Lab"),
            ("re-registration", "Re-Registration"),
            ("other", "Other"),
        ):
            FeeHead.objects.get_or_create(key=key, defaults={"label": label})

        users = [
            ("superadmin", "Super Admin", "superadmin", True),
            ("admin", "Admin", "admin", False),
            ("accountant", "Accounts Officer", "accountant", False),
            ("teacher", "Demo Teacher", "teacher", False),
            ("parent", "Demo Guardian", "parent", False),
        ]
        passwords = {"superadmin": "super123", "admin": "admin123", "accountant": "account123", "teacher": "teacher123", "parent": "parent123"}
        for username, name, role, is_super in users:
            user, created = User.objects.get_or_create(
                username=username,
                defaults={"name": name, "role": role, "status": "active"},
            )
            user.set_password(passwords[username])
            user.role = role
            user.status = "active"
            user.is_active = True
            # Set both directions: an install where `admin` used to be the
            # platform super admin must lose the flags, not just fail to gain
            # them. is_staff also decides Django-admin access, so only the one
            # super admin keeps it.
            user.is_staff = bool(is_super)
            user.is_superuser = bool(is_super)
            user.save()

        self.stdout.write(self.style.SUCCESS(
            "Seeded 18 modules + active subscription + config + SMS balance.\n"
            "Seeded Classes 1-10 (9 & 10 with Science/Arts/Commerce departments).\n"
            "Seeded NCTB subject catalogue for every class.\n"
            "Logins: superadmin/super123, admin/admin123, accountant/account123, teacher/teacher123, parent/parent123"
        ))

    @staticmethod
    def _seed_subjects():
        """NCTB subject catalogue (2025 structure, national curriculum 2012).

        Idempotent: existing (class, department, label) rows are left alone,
        so re-running never duplicates and hand-added subjects survive.
        """
        from academics.models import Department, Subject, Unit

        common = {
            "Class 1": ["Bangla", "English", "Mathematics"],
            "Class 2": ["Bangla", "English", "Mathematics"],
            "Class 3": ["Bangla", "English", "Mathematics", "Religion", "Bangladesh and Global Studies"],
            "Class 4": ["Bangla", "English", "Mathematics", "Religion", "Bangladesh and Global Studies", "Science"],
            "Class 5": ["Bangla", "English", "Mathematics", "Religion", "Bangladesh and Global Studies", "Science"],
            "Class 6": ["Bangla 1st Paper", "Bangla 2nd Paper", "English 1st Paper", "English 2nd Paper", "Mathematics", "Religion", "ICT", "Bangladesh and Global Studies", "Science"],
            "Class 7": ["Bangla 1st Paper", "Bangla 2nd Paper", "English 1st Paper", "English 2nd Paper", "Mathematics", "Religion", "ICT", "Bangladesh and Global Studies", "Science"],
            "Class 8": ["Bangla 1st Paper", "Bangla 2nd Paper", "English 1st Paper", "English 2nd Paper", "Mathematics", "Religion", "ICT", "Bangladesh and Global Studies", "Science"],
            "Class 9": ["Bangla 1st Paper", "Bangla 2nd Paper", "English 1st Paper", "English 2nd Paper", "Mathematics", "Religion", "ICT", "Career Education", "Physical Education"],
            "Class 10": ["Bangla 1st Paper", "Bangla 2nd Paper", "English 1st Paper", "English 2nd Paper", "Mathematics", "Religion", "ICT", "Career Education", "Physical Education"],
        }
        dept_wise = {
            "Science": ["Physics", "Chemistry", "Biology", "Higher Mathematics", "Bangladesh and Global Studies"],
            "Arts": ["History", "Geography and Environment", "Economics", "Civics and Citizenship", "Science"],
            "Commerce": ["Business Entrepreneurship", "Accounting", "Finance and Banking", "Science"],
        }
        for class_label, labels in common.items():
            unit = Unit.objects.filter(label=class_label).first()
            if not unit:
                continue
            for label in labels:
                if Subject.objects.filter(
                    unit=unit, department__isnull=True, label__iexact=label
                ).exists():
                    continue
                Subject.objects.create(
                    label=label, category="subject", unit=unit,
                    unit_name=unit.label, department=None,
                    status=Subject.FeeType.SUBJECT, is_active=True,
                )
            if class_label not in ("Class 9", "Class 10"):
                continue
            for dep_label, dep_subjects in dept_wise.items():
                department = Department.objects.filter(
                    unit=unit, label__iexact=dep_label
                ).first()
                if not department:
                    continue
                for label in dep_subjects:
                    if Subject.objects.filter(
                        unit=unit, department=department, label__iexact=label
                    ).exists():
                        continue
                    Subject.objects.create(
                        label=label, category="subject", unit=unit,
                        unit_name=unit.label, department=department,
                        status=Subject.FeeType.SUBJECT, is_active=True,
                    )
