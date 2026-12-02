"""The platform super admin and the institute admin are two different logins.

`admin/admin123` belongs to the school. The platform account is
`superadmin/super123` and is the only one with the superuser/staff flags.
An install seeded by an older version shipped `admin` as the super admin, so
the repair path (re-running the seed command) must demote it without silently
replacing its password.
"""

from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from core.models import Module, Subscription
from core.module_catalog import MODULE_KEYS

from .models import User


class DemoAccountRoleTests(TestCase):
    def _seed(self, *args):
        call_command("seed_demo_accounts", *args, stdout=StringIO())

    def test_a_fresh_seed_separates_the_two_admins(self):
        self._seed()

        admin = User.objects.get(username="admin")
        self.assertEqual(admin.role, User.Role.ADMIN)
        self.assertFalse(admin.is_superuser)
        self.assertFalse(admin.is_staff)
        self.assertTrue(admin.check_password("admin123"))

        superadmin = User.objects.get(username="superadmin")
        self.assertEqual(superadmin.role, User.Role.SUPERADMIN)
        self.assertTrue(superadmin.is_superuser)
        self.assertTrue(superadmin.is_staff)
        self.assertTrue(superadmin.check_password("super123"))

    def test_an_old_admin_promoted_to_superadmin_is_demoted(self):
        User.objects.create_user(
            username="admin",
            password="kept-password",
            name="Admin",
            role=User.Role.SUPERADMIN,
            is_superuser=True,
            is_staff=True,
        )

        self._seed()

        admin = User.objects.get(username="admin")
        self.assertEqual(admin.role, User.Role.ADMIN)
        self.assertFalse(admin.is_superuser)
        self.assertFalse(admin.is_staff)
        # Plain re-seed repairs the role but leaves the password alone.
        self.assertTrue(admin.check_password("kept-password"))
        self.assertTrue(User.objects.filter(username="superadmin").exists())


class EnsurePlatformSetupTests(TestCase):
    def test_it_fills_the_catalogue_and_creates_the_missing_subscription(self):
        Module.objects.all().delete()
        Subscription.objects.all().delete()

        call_command("ensure_platform_setup", stdout=StringIO())

        self.assertEqual(Module.objects.count(), len(MODULE_KEYS))
        sub = Subscription.objects.filter(status=Subscription.Status.ACTIVE).first()
        self.assertIsNotNone(sub)
        self.assertEqual(sorted(sub.enabled_modules), sorted(MODULE_KEYS))

        admin = User.objects.get(username="admin")
        superadmin = User.objects.get(username="superadmin")
        self.assertEqual(admin.role, User.Role.ADMIN)
        self.assertFalse(admin.is_superuser)
        self.assertEqual(superadmin.role, User.Role.SUPERADMIN)
        self.assertTrue(superadmin.is_superuser)

    def test_it_leaves_an_existing_subscription_and_passwords_alone(self):
        Module.objects.all().delete()
        Subscription.objects.all().delete()
        Subscription.objects.create(
            status=Subscription.Status.ACTIVE,
            enabled_modules=["core", "payment"],
        )
        admin = User.objects.create_user(
            username="admin",
            password="kept-password",
            name="Admin",
            role=User.Role.ADMIN,
        )

        call_command("ensure_platform_setup", stdout=StringIO())

        sub = Subscription.objects.filter(status=Subscription.Status.ACTIVE).first()
        self.assertEqual(sorted(sub.enabled_modules), ["core", "payment"])
        admin.refresh_from_db()
        self.assertTrue(admin.check_password("kept-password"))
