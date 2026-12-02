"""Repair the platform half of an existing install, without touching school data.

An install that was seeded before this release can have three problems that all
show up as "modules will not lock/unlock":

* the module catalogue is missing keys the frontend knows (old ``seed_school``),
* there is no active ``Subscription`` row, so ``PUT /coaching/modules`` answers
  ``No active subscription found`` while ``GET`` still fails open with every key,
* ``admin`` is the platform super admin, so the institute admin and the platform
  account are the same login.

This command fixes only those three things — it never creates classes,
subjects, students or fee heads, and it never changes an existing password
unless asked. Safe to re-run.

    python manage.py ensure_platform_setup
    python manage.py ensure_platform_setup --reset-passwords

Run it on the box that owns the database (Render Shell / the VPS).
"""

from django.core.management.base import BaseCommand

from accounts.models import User
from core.models import Module, Subscription
from core.module_catalog import MODULE_CATALOG, MODULE_KEYS, module_defaults

SUPERADMIN_USERNAME = "superadmin"
SUPERADMIN_PASSWORD = "super123"
ADMIN_USERNAME = "admin"
ADMIN_PASSWORD = "admin123"


class Command(BaseCommand):
    help = (
        "Sync the module catalogue, create the missing active subscription and "
        "separate the platform super admin from the institute admin."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--reset-passwords",
            action="store_true",
            help="also set the default passwords on accounts that already exist",
        )

    def handle(self, *args, **options):
        reset = options["reset_passwords"]
        created_modules = 0
        for row in MODULE_CATALOG:
            _, created = Module.objects.update_or_create(
                key=row[0], defaults=module_defaults(row)
            )
            created_modules += int(created)
        total = Module.objects.count()
        self.stdout.write(
            f"modules  catalogue {total} key(s) ({created_modules} new)"
        )

        sub = Subscription.objects.filter(status=Subscription.Status.ACTIVE).first()
        if sub is None:
            sub = Subscription.objects.create(
                status=Subscription.Status.ACTIVE,
                enabled_modules=list(MODULE_KEYS),
            )
            self.stdout.write(
                f"modules  created active subscription with {len(MODULE_KEYS)} key(s)"
            )
        else:
            self.stdout.write(
                f"modules  kept active subscription ({len(sub.enabled_modules or [])} key(s))"
            )

        self._account(
            SUPERADMIN_USERNAME,
            "Super Admin",
            User.Role.SUPERADMIN,
            SUPERADMIN_PASSWORD,
            reset,
            is_super=True,
        )
        self._account(
            ADMIN_USERNAME,
            "Admin",
            User.Role.ADMIN,
            ADMIN_PASSWORD,
            reset,
            is_super=False,
        )

        if reset:
            note = (
                f"Passwords set: {SUPERADMIN_USERNAME}/{SUPERADMIN_PASSWORD}, "
                f"{ADMIN_USERNAME}/{ADMIN_PASSWORD}."
            )
        else:
            note = (
                "Existing passwords were kept. If you do not know the super "
                "admin password, re-run with --reset-passwords to set "
                f"{SUPERADMIN_USERNAME}/{SUPERADMIN_PASSWORD} and "
                f"{ADMIN_USERNAME}/{ADMIN_PASSWORD}."
            )
        self.stdout.write(self.style.SUCCESS("Platform setup complete. " + note))

    def _account(self, username, name, role, password, reset, is_super):
        user = User.objects.filter(username__iexact=username).first()
        created = user is None
        if created:
            user = User(username=username)

        changed_role = user.role != role
        user.username = username
        user.name = name
        user.role = role
        user.status = User.Status.ACTIVE
        user.is_active = True
        user.is_staff = is_super
        user.is_superuser = is_super
        if created or reset:
            user.set_password(password)
        user.save()

        if created:
            self.stdout.write(f"account  created {username} ({role})")
        elif reset:
            self.stdout.write(f"account  reset   {username} ({role})")
        elif changed_role:
            self.stdout.write(
                f"account  repaired {username} ({role}; flags synced, password kept)"
            )
        else:
            self.stdout.write(f"account  kept    {username} ({role})")
