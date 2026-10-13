"""The platform settings must not be reachable by simply being signed in.

These three screens set the admin's own password, rewrite which paid modules the
institute has, and report platform-wide counts. All three live in the super-admin
area of the frontend, which is a client and can be skipped, and all three sit on
paths the module gate maps to "no module" -- because they are platform screens
rather than a locked feature. So the only thing between a signed-in parent and
the institute's admin password was the ``IsAuthenticated`` default.

Each test below is a specific way in, and each one asserts what the fix bought:
the wrong role is refused, and the right role still gets through.
"""

from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import User
from academics.models import Unit
from core.models import Module, Subscription
from exams.models import Exam, ExamTemplate, ExamTemplateSubject


class PlatformPermissionTestBase(TestCase):
    def setUp(self):
        self.client = APIClient()
        for key, name in (
            ("core", "Admin Core"),
            ("scanning", "Scanning"),
            ("payment", "Payment"),
        ):
            # get_or_create because these rows are seeded by a migration and the
            # key is unique, so a plain create() would be a second row or a crash.
            Module.objects.get_or_create(
                key=key,
                defaults={"name": name, "status": Module.Status.ACTIVE},
            )
        self.subscription = Subscription.objects.create(
            status=Subscription.Status.ACTIVE, enabled_modules=["core", "scanning"]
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


class AdminCredentialsGateTests(PlatformPermissionTestBase):
    """The endpoint that hands over the whole system."""

    def test_a_parent_cannot_replace_the_admin_password(self):
        response = self.as_user(self.parent).post(
            "/admin/credentials",
            {"email": "attacker@example.com", "password": "new-password"},
            format="json",
        )
        self.assertEqual(response.status_code, 403)
        # The one thing that must not have happened.
        self.assertNotEqual(
            User.objects.filter(role=User.Role.ADMIN).first().username,
            "attacker@example.com",
        )

    def test_a_teacher_cannot_replace_the_admin_password(self):
        response = self.as_user(self.teacher).post(
            "/admin/credentials",
            {"email": "attacker@example.com", "password": "new-password"},
            format="json",
        )
        self.assertEqual(response.status_code, 403)

    def test_an_accountant_cannot_replace_the_admin_password(self):
        response = self.as_user(self.accountant).post(
            "/admin/credentials",
            {"email": "attacker@example.com", "password": "new-password"},
            format="json",
        )
        self.assertEqual(response.status_code, 403)

    def test_even_the_institute_admin_cannot_replace_the_admin_login_here(self):
        # Deliberate. The super-admin screen is the only way in, so a compromised
        # institute admin cannot use this to entrench itself, and there is no
        # ordinary "forgot my admin password" path to reason about here.
        response = self.as_user(self.admin).post(
            "/admin/credentials",
            {"email": "boss@example.com", "password": "new-password"},
            format="json",
        )
        self.assertEqual(response.status_code, 403)

    def test_a_superadmin_still_can(self):
        response = self.as_user(self.superadmin).post(
            "/admin/credentials",
            {"email": "boss@example.com", "password": "new-password"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            User.objects.get(role=User.Role.ADMIN).username, "boss@example.com"
        )

    def test_a_signed_out_caller_cannot(self):
        response = self.client.post(
            "/admin/credentials",
            {"email": "attacker@example.com", "password": "new-password"},
            format="json",
        )
        self.assertIn(response.status_code, (401, 403))

    def test_reading_the_admin_login_is_gated_the_same_way(self):
        # Not a secret worth much on its own, but it is the same screen and the
        # same disclosure: if the read is open, the endpoint is not really
        # platform-only, and the next change to add a field to it will not be
        # reviewed as carefully.
        self.assertEqual(self.as_user(self.parent).get("/admin/credentials").status_code, 403)
        self.assertEqual(
            self.as_user(self.superadmin).get("/admin/credentials").status_code, 200
        )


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
            {"enabledModules": ["core", "scanning", "payment"]},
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
        self.assertIn("scanning", self.subscription.enabled_modules)

    def test_a_superadmin_still_can(self):
        response = self.as_user(self.superadmin).put(
            "/coaching/modules", {"enabledModules": ["core", "payment"]}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.subscription.refresh_from_db()
        self.assertIn("payment", self.subscription.enabled_modules)


class PlatformDashboardGateTests(PlatformPermissionTestBase):
    def test_a_parent_cannot_read_platform_wide_counts(self):
        # Student, teacher and staff totals are the whole platform's, not this
        # institute's. One coach counting another's roll is a small thing to hand
        # out by accident, and the screen it belongs on already says super admin.
        response = self.as_user(self.parent).get("/super-admin/dashboard")
        self.assertEqual(response.status_code, 403)

    def test_an_accountant_cannot_either(self):
        self.assertEqual(
            self.as_user(self.accountant).get("/super-admin/dashboard").status_code, 403
        )

    def test_a_superadmin_can(self):
        self.assertEqual(
            self.as_user(self.superadmin).get("/super-admin/dashboard").status_code, 200
        )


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


class ExamSubjectFilterTests(TestCase):
    """Filtering exams by subject joins through the template, and needs distinct().

    The subject list lives on the template as one row per subject, so a search
    for "en" is a reverse join. A paper carrying both "English" and "General
    English" matches on both rows and came back as two identical exams.
    """

    def setUp(self):
        # /omr is gated on the mcq module, so the row and the subscription both
        # have to be there for the request to reach the view at all.
        Module.objects.get_or_create(
            key="mcq", defaults={"name": "MCQ", "status": Module.Status.ACTIVE}
        )
        Subscription.objects.create(
            status=Subscription.Status.ACTIVE, enabled_modules=["mcq"]
        )
        self.unit = Unit.objects.create(label="Class 10", public_id="unit-10")
        self.template = ExamTemplate.objects.create(name="Paper", omr_set="1", rows=10)
        for name in ("English", "General English", "Bangla"):
            ExamTemplateSubject.objects.create(
                template=self.template, subject=name, total_questions=10
            )
        self.exam = Exam.objects.create(
            exam_name="Mid-term",
            exam_date="2026-01-04",
            template=self.template,
            unit=self.unit,
        )
        self.user = User.objects.create_user(
            username="boss", password="pw-long-enough", name="Boss", role=User.Role.ADMIN
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_a_paper_matching_on_two_subjects_is_listed_once(self):
        rows = self.client.get("/omr?subject=en").json()["data"]
        # One paper, one row. Before distinct() this was two.
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["examName"], "Mid-term")

    def test_a_search_matching_one_subject_still_finds_it(self):
        rows = self.client.get("/omr?subject=Bangla").json()["data"]
        self.assertEqual(len(rows), 1)

    def test_a_search_matching_nothing_returns_nothing(self):
        self.assertEqual(self.client.get("/omr?subject=Physics").json()["data"], [])

    def test_the_list_still_reports_every_subject_on_the_paper(self):
        # distinct() collapses the rows the join produced; it must not collapse
        # the paper's own subject list, which is what the filter matched on.
        rows = self.client.get("/omr?subject=en").json()["data"]
        self.assertEqual(
            [s["subject"] for s in rows[0]["subjects"]],
            ["English", "General English", "Bangla"],
        )
