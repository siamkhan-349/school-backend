"""The platform settings must not be reachable by simply being signed in.

These screens rewrite which paid modules the institute has and change the
signed-in user's own password. Both live in areas of the frontend that are only
a client, and both sit on paths the module gate maps to "no module" -- because
they are platform screens rather than a locked feature. So the only thing
between a signed-in parent and the institute's entitlements was the
``IsAuthenticated`` default.

Each test below is a specific way in, and each one asserts what the fix bought:
the wrong role is refused, and the right role still gets through.
"""

from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import User
from core.models import Module, Subscription


class PlatformPermissionTestBase(TestCase):
    def setUp(self):
        self.client = APIClient()
        for key, name in (
            ("core", "Admin Core"),
            ("notice", "Notice"),
            ("payment", "Payment"),
        ):
            # get_or_create: the key is unique, so re-running this fixture on a
            # database that already carries the row must not crash.
            Module.objects.get_or_create(
                key=key,
                defaults={"name": name, "status": Module.Status.ACTIVE},
            )
        self.subscription = Subscription.objects.create(
            status=Subscription.Status.ACTIVE, enabled_modules=["core", "notice"]
        )
        self.admin = self._user("boss", User.Role.ADMIN)
        self.parent = self._user("mum", User.Role.PARENT)
        self.teacher = self._user("sir", User.Role.TEACHER)
        self.accountant = self._user("mister", User.Role.ACCOUNTANT)
        self.superadmin = self._user("platform", User.Role.SUPERADMIN)

    def _user(self, username, role):
        return User.objects.create_user(
            username=username, password="pw-long-enough", name=username, role=role
        )

    def as_user(self, user):
        self.client.force_authenticate(user)
        return self.client


class ModuleEntitlementGateTests(PlatformPermissionTestBase):
    """Reading the entitlements is open; rewriting them is not."""

    def test_anyone_signed_in_may_read_them(self):
        # The whole admin panel reads this on load to decide which navigation to
        # draw, so gating the read would hide the menu rather than protect
        # anything. This test exists to stop that read ever being tightened by
        # accident and taken for an improvement.
        for user in (self.parent, self.teacher, self.accountant, self.admin):
            response = self.as_user(user).get("/coaching/modules")
            self.assertEqual(response.status_code, 200, user.username)
            self.assertIn("enabledModules", response.json()["data"])

    def test_a_parent_cannot_unlock_a_paid_module(self):
        response = self.as_user(self.parent).put(
            "/coaching/modules",
            {"enabledModules": ["core", "notice", "payment"]},
            format="json",
        )
        self.assertEqual(response.status_code, 403)
        # No feature quietly switched on for the whole institute.
        self.subscription.refresh_from_db()
        self.assertNotIn("payment", self.subscription.enabled_modules)

    def test_a_teacher_cannot_switch_modules_off_either(self):
        response = self.as_user(self.teacher).put(
            "/coaching/modules", {"enabledModules": ["core"]}, format="json"
        )
        self.assertEqual(response.status_code, 403)
        self.subscription.refresh_from_db()
        self.assertIn("notice", self.subscription.enabled_modules)

    def test_a_superadmin_still_can(self):
        response = self.as_user(self.superadmin).put(
            "/coaching/modules", {"enabledModules": ["core", "payment"]}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.subscription.refresh_from_db()
        self.assertIn("payment", self.subscription.enabled_modules)

    def test_the_first_lock_creates_a_missing_subscription(self):
        # Older installs were seeded without a Subscription row. The read path
        # fails open, but the write used to answer "No active subscription
        # found" forever — a module could never be locked or unlocked.
        Subscription.objects.all().delete()
        response = self.as_user(self.superadmin).put(
            "/coaching/modules", {"enabledModules": ["core", "payment"]}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        sub = Subscription.objects.filter(status=Subscription.Status.ACTIVE).first()
        self.assertIsNotNone(sub)
        self.assertEqual(sorted(sub.enabled_modules), ["core", "payment"])

    def test_a_key_missing_from_the_catalogue_is_named_not_dropped(self):
        # A key the frontend knows but this database never seeded used to be
        # filtered out silently, so the toggle looked like it did nothing.
        Module.objects.filter(key="website").delete()
        response = self.as_user(self.superadmin).put(
            "/coaching/modules",
            {"enabledModules": ["core", "payment", "website"]},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("website", response.json()["message"])
        self.subscription.refresh_from_db()
        self.assertNotIn("website", self.subscription.enabled_modules)

    def test_a_read_back_without_a_list_still_answers(self):
        response = self.as_user(self.superadmin).put(
            "/coaching/modules", {}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("enabledModules", response.json()["data"])


class ChangePasswordScopeTests(PlatformPermissionTestBase):
    """The account being changed comes from the session, not from the body."""

    def _change(self, user, body):
        return self.as_user(user).put("/auth/change-password", body, format="json")

    def test_a_user_can_change_their_own(self):
        response = self._change(
            self.parent,
            {
                "username": "mum",
                "currentPassword": "pw-long-enough",
                "newPassword": "another-one",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(User.objects.get(username="mum").check_password("another-one"))

    def test_the_username_may_be_left_out_entirely(self):
        # The body naming the account is now optional and, where present, only
        # checked. The session is what decides.
        response = self._change(
            self.parent,
            {"currentPassword": "pw-long-enough", "newPassword": "another-one"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(User.objects.get(username="mum").check_password("another-one"))

    def test_a_user_cannot_aim_it_at_somebody_else(self):
        response = self._change(
            self.parent,
            {
                "username": "sir",
                "currentPassword": "pw-long-enough",
                "newPassword": "hijacked",
            },
        )
        self.assertEqual(response.status_code, 403)
        # And the named account is untouched, which is the point of checking.
        self.assertTrue(User.objects.get(username="sir").check_password("pw-long-enough"))

    def test_naming_an_account_that_does_not_exist_is_refused_not_disclosed(self):
        # 403 rather than 404, because which usernames exist is not this
        # endpoint's business to disclose.
        response = self._change(
            self.parent,
            {
                "username": "nobody-at-all",
                "currentPassword": "pw-long-enough",
                "newPassword": "another-one",
            },
        )
        self.assertEqual(response.status_code, 403)

    def test_the_current_password_is_still_required(self):
        response = self._change(
            self.parent, {"username": "mum", "newPassword": "another-one"}
        )
        self.assertEqual(response.status_code, 400)
        self.assertTrue(User.objects.get(username="mum").check_password("pw-long-enough"))


class RemovedPlatformSurfaceTests(PlatformPermissionTestBase):
    """The UI-unused platform endpoints stay removed (H16b, session 10).

    /super-admin/dashboard (the super-admin screen composes its numbers from
    the regular students/teachers/payments endpoints), /modules + /modules/<key>
    (the pricing catalog the school UI never read), /admin/credentials (admin
    login replacement with no caller) and the /coach-admins/password alias were
    removed. This guards against them coming back in a merge by accident.
    """

    def test_removed_routes_are_gone(self):
        user = self.superadmin
        self.assertEqual(
            self.as_user(user).get("/super-admin/dashboard").status_code, 404
        )
        self.assertEqual(self.as_user(user).get("/modules").status_code, 404)
        self.assertEqual(
            self.as_user(user)
            .put("/modules/core", {"basePrice": 1}, format="json")
            .status_code,
            404,
        )
        # /admin/credentials sits under the Django admin mount, so with our
        # route gone the admin's own machinery answers: a slash redirect for
        # the bare path, a 404 once followed. A re-added route (superadmin
        # only, so `user` would get 200) fails this immediately.
        self.assertIn(
            self.as_user(user).get("/admin/credentials").status_code, (302, 404)
        )
        self.assertIn(
            self.as_user(user)
            .post(
                "/admin/credentials",
                {"email": "a@b.co", "password": "secret123"},
                format="json",
            )
            .status_code,
            (302, 403, 404),  # slash redirect / admin CSRF refusal / gone
        )
        self.assertEqual(
            self.as_user(user)
            .post(
                "/coach-admins/password",
                {"currentPassword": "x", "newPassword": "y"},
                format="json",
            )
            .status_code,
            404,
        )

    def test_removed_parent_routes_are_gone(self):
        """H17 F4: the scoped parent trio had no UI caller (the portal reads
        /students, /students/<id>/payments and /parent/results instead)."""
        user = self.superadmin
        for path in ("/parent/children", "/parent/dashboard", "/parent/fees"):
            self.assertEqual(self.as_user(user).get(path).status_code, 404, path)


class StaffAttendanceModuleGateTests(PlatformPermissionTestBase):
    """Staff attendance rides with Payroll, not with student Attendance.

    The monthly salary sheet reads its present/absent/late counts from staff
    attendance, so a school running Payroll without the student Attendance
    module must still be able to punch staff cards — and the student module
    alone must not open the staff punches.
    """

    def _enable(self, *keys):
        self.subscription.enabled_modules = list(keys)
        self.subscription.save(update_fields=["enabled_modules"])

    def _punch_list(self):
        return self.as_user(self.admin).get(
            "/staff-attendance", {"date": "2026-01-01"}
        )

    def test_payroll_opens_staff_attendance(self):
        self._enable("core", "payroll")
        self.assertEqual(self._punch_list().status_code, 200)

    def test_attendance_alone_does_not_open_staff_attendance(self):
        self._enable("core", "attendance")
        self.assertEqual(self._punch_list().status_code, 403)

