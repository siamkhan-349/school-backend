"""The single school-admin login lives on the super-admin System page.

One school means one admin account. The super admin sets its username and
password there; the admin itself can change only its own password from My
Profile. The school's Users screen must not list the admin row, which is what
stops one admin from aiming a password reset at another.
"""

from django.test import TestCase
from rest_framework.test import APIClient

from core.models import Subscription

from .models import User


class SchoolAdminAccountTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        # The school's /coaching/users screen is gated by the Users module.
        Subscription.objects.create(
            status=Subscription.Status.ACTIVE,
            enabled_modules=["core", "users"],
        )
        self.superadmin = self._user("platform", User.Role.SUPERADMIN)
        self.admin = self._user("boss", User.Role.ADMIN)
        self.teacher = self._user("sir", User.Role.TEACHER)

    def _user(self, username, role):
        return User.objects.create_user(
            username=username,
            password="pw-long-enough",
            name=username,
            role=role,
        )

    def as_user(self, user):
        self.client.force_authenticate(user)
        return self.client

    def save_admin(self, **overrides):
        payload = {
            "name": "School Admin",
            "username": "principal",
            "phone": "01712345678",
            "password": "newpass123",
            "status": "active",
        }
        payload.update(overrides)
        return self.as_user(self.superadmin).put(
            "/system/admin", payload, format="json"
        )

    def test_superadmin_reads_the_single_admin_login(self):
        response = self.as_user(self.superadmin).get("/system/admin")
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        self.assertEqual(data["username"], "boss")
        self.assertNotIn("password", data)

    def test_superadmin_renames_admin_and_resets_the_password(self):
        response = self.save_admin()
        self.assertEqual(response.status_code, 200)
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.name, "School Admin")
        self.assertEqual(self.admin.username, "principal")
        self.assertEqual(self.admin.phone, "01712345678")
        self.assertEqual(self.admin.status, User.Status.ACTIVE)
        self.assertTrue(self.admin.check_password("newpass123"))

    def test_blank_password_keeps_the_current_one(self):
        response = self.save_admin(password="")
        self.assertEqual(response.status_code, 200)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.check_password("pw-long-enough"))

    def test_short_password_is_refused(self):
        response = self.save_admin(password="12345")
        self.assertEqual(response.status_code, 400)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.check_password("pw-long-enough"))

    def test_duplicate_username_is_refused(self):
        response = self.save_admin(username="platform")
        self.assertEqual(response.status_code, 400)
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.username, "boss")

    def test_the_screen_manages_only_the_first_admin(self):
        second = self._user("second", User.Role.ADMIN)
        response = self.as_user(self.superadmin).get("/system/admin")
        self.assertEqual(response.json()["data"]["username"], "boss")

        response = self.save_admin()
        self.assertEqual(response.status_code, 200)
        self.admin.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(self.admin.username, "principal")
        self.assertEqual(second.username, "second")

    def test_missing_admin_can_be_created_from_the_screen(self):
        self.admin.delete()
        response = self.as_user(self.superadmin).get("/system/admin")
        self.assertIsNone(response.json()["data"])

        response = self.save_admin()
        self.assertEqual(response.status_code, 200)
        created = User.objects.get(role=User.Role.ADMIN)
        self.assertEqual(created.username, "principal")
        self.assertTrue(created.check_password("newpass123"))

    def test_non_superadmin_cannot_read_or_write_the_admin_login(self):
        for user in (self.admin, self.teacher):
            with self.subTest(user=user.username):
                self.assertEqual(
                    self.as_user(user).get("/system/admin").status_code, 403
                )
                self.assertEqual(
                    self.as_user(user)
                    .put(
                        "/system/admin",
                        {
                            "name": "Sneaky",
                            "username": "sneaky",
                            "password": "secret123",
                        },
                        format="json",
                    )
                    .status_code,
                    403,
                )

    def test_school_users_screen_hides_the_admin_row(self):
        response = self.as_user(self.admin).get("/coaching/users")
        self.assertEqual(response.status_code, 200)
        usernames = [row["username"] for row in response.json()["data"]]
        self.assertNotIn("boss", usernames)
        self.assertNotIn("platform", usernames)
        self.assertIn("sir", usernames)

    def test_school_users_screen_cannot_edit_or_delete_the_admin(self):
        client = self.as_user(self.admin)

        response = client.put(
            f"/coaching/users/{self.admin.public_id}",
            {"username": "renamed", "password": "hijacked123"},
            format="json",
        )
        self.assertEqual(response.status_code, 404)
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.username, "boss")
        self.assertTrue(self.admin.check_password("pw-long-enough"))

        response = client.delete(f"/coaching/users/{self.admin.public_id}")
        self.assertEqual(response.status_code, 404)
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())

    def test_coaching_users_cannot_create_an_admin_login(self):
        response = self.as_user(self.admin).post(
            "/coaching/users",
            {
                "name": "Sneaky",
                "username": "sneaky",
                "password": "secret123",
                "role": "admin",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(User.objects.filter(username="sneaky").exists())

    def test_admin_can_change_its_own_password(self):
        response = self.as_user(self.admin).put(
            "/auth/change-password",
            {
                "currentPassword": "pw-long-enough",
                "newPassword": "newpass123",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.check_password("newpass123"))
        self.assertEqual(self.admin.username, "boss")

    def test_admin_cannot_name_another_account_in_change_password(self):
        response = self.as_user(self.admin).put(
            "/auth/change-password",
            {
                "username": "platform",
                "currentPassword": "pw-long-enough",
                "newPassword": "newpass123",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 403)
        self.superadmin.refresh_from_db()
        self.assertTrue(self.superadmin.check_password("pw-long-enough"))
