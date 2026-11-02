"""Forgot-password OTP flow and the user-delete guard on the Users screen.

Phone-only parent/teacher logins come into the world with no password, so the
OTP flow is their only way in. The delete guard makes the Users screen answer
"block" while a login still owns students (parents) or a teacher profile.
"""

from django.core.cache import cache
from django.conf import settings
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from core.models import Subscription
from sms.models import SmsMessage
from staff.models import Teacher

from .models import PasswordResetOTP, User


class OTPFlowBase(TestCase):
    def setUp(self):
        cache.clear()  # the OTP throttle caches history per IP across tests
        self.client = APIClient()
        Subscription.objects.create(
            status=Subscription.Status.ACTIVE, enabled_modules=["core", "users"]
        )
        self.parent = User.objects.create_user(
            username="01700000001",
            password=None,
            name="Mum",
            role=User.Role.PARENT,
            phone="01700000001",
        )
        self.parent.set_unusable_password()
        self.parent.save(update_fields=["password"])


class RequestOTPTests(OTPFlowBase):
    def test_unknown_phone_gets_the_generic_answer_and_no_otp(self):
        response = self.client.post(
            "/auth/forgot-password",
            {"identifier": "01999999999"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["data"])
        self.assertEqual(PasswordResetOTP.objects.count(), 0)
        self.assertEqual(SmsMessage.objects.count(), 0)

    def test_known_phone_issues_code_and_sms_row(self):
        response = self.client.post(
            "/auth/forgot-password",
            {"identifier": "01700000001"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(PasswordResetOTP.objects.count(), 1)
        self.assertEqual(SmsMessage.objects.count(), 1)
        row = SmsMessage.objects.get(recipient_type="forgot_password")
        self.assertIn("password reset code", row.message)

    def test_the_phone_typed_with_formatting_still_resolves(self):
        self.client.post(
            "/auth/forgot-password",
            {"identifier": "+8801700000001"},
            format="json",
        )
        self.assertEqual(PasswordResetOTP.objects.count(), 1)

    def test_inactive_account_never_receives_a_code(self):
        self.parent.status = User.Status.INACTIVE
        self.parent.save(update_fields=["status"])
        self.client.post(
            "/auth/forgot-password", {"identifier": "01700000001"}, format="json"
        )
        self.assertEqual(PasswordResetOTP.objects.count(), 0)
        self.assertEqual(SmsMessage.objects.count(), 0)

    def test_blank_identifier_is_handled_without_leaking_anything(self):
        response = self.client.post(
            "/auth/forgot-password", {"identifier": ""}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(PasswordResetOTP.objects.count(), 0)


@override_settings(DEBUG=True)
class ConfirmOTPTests(OTPFlowBase):
    def request_otp(self):
        return self.client.post(
            "/auth/forgot-password", {"identifier": "01700000001"}, format="json"
        ).json()["data"]["devCode"]

    def confirm(self, code, password="mum-pass-1"):
        return self.client.post(
            "/auth/reset-password",
            {"identifier": "01700000001", "code": code, "newPassword": password},
            format="json",
        )

    def test_correct_code_sets_the_first_password(self):
        code = self.request_otp()
        response = self.confirm(code)
        self.assertEqual(response.status_code, 200, response.data)
        self.parent.refresh_from_db()
        self.assertTrue(self.parent.check_password("mum-pass-1"))

    def test_a_used_code_cannot_be_replayed(self):
        code = self.request_otp()
        self.confirm(code)
        second = self.confirm(code, "hunter-22")
        self.assertEqual(second.status_code, 400)
        self.parent.refresh_from_db()
        self.assertTrue(self.parent.check_password("mum-pass-1"))

    def test_wrong_codes_are_counted_then_locked(self):
        code = self.request_otp()
        wrong = "000000" if code != "000000" else "000001"
        for _ in range(PasswordResetOTP.MAX_ATTEMPTS):
            response = self.confirm(wrong)
            self.assertEqual(response.status_code, 400)
        otp = PasswordResetOTP.objects.first()
        otp.refresh_from_db()
        self.assertEqual(otp.attempts, PasswordResetOTP.MAX_ATTEMPTS)
        # Even the right code refuses now — a fresh request must be made.
        locked = self.confirm(code)
        self.assertEqual(locked.status_code, 400)
        self.assertIn("new otp", locked.json()["message"].lower())

    def test_short_password_is_refused_without_burning_the_code(self):
        code = self.request_otp()
        response = self.confirm(code, "123")
        self.assertEqual(response.status_code, 400)
        otp = PasswordResetOTP.objects.first()
        otp.refresh_from_db()
        self.assertFalse(otp.is_used)
        self.assertEqual(otp.attempts, 0)

    def test_expired_code_is_refused(self):
        code = self.request_otp()
        otp = PasswordResetOTP.objects.first()
        otp.expires_at = timezone.now() - timezone.timedelta(seconds=1)
        otp.save(update_fields=["expires_at"])
        response = self.confirm(code)
        self.assertEqual(response.status_code, 400)
        self.assertIn("expired", response.json()["message"].lower())

    def test_settings_debug_flag_decides_the_dev_code(self):
        # Production (DEBUG off) must never hand the code to the client.
        with override_settings(DEBUG=False):
            data = self.client.post(
                "/auth/forgot-password", {"identifier": "01700000001"}, format="json"
            ).json()["data"]
            self.assertIsNone(data)


class DeleteGuardTests(OTPFlowBase):
    def as_admin(self):
        admin = User.objects.create_user(
            username="boss", password="pw-long-enough", name="Boss", role=User.Role.ADMIN
        )
        return self.client.force_authenticate(admin)

    def test_parent_with_children_refuses_delete(self):
        self.parent.children_refs = [{"id": 101}]
        self.parent.save(update_fields=["children_refs"])
        self.as_admin()
        response = self.client.delete(f"/coaching/users/{self.parent.public_id}")
        self.assertEqual(response.status_code, 400)
        self.assertTrue(User.objects.filter(pk=self.parent.pk).exists())

    def test_childless_parent_can_be_deleted(self):
        self.as_admin()
        response = self.client.delete(f"/coaching/users/{self.parent.public_id}")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(pk=self.parent.pk).exists())

    def test_linked_teacher_refuses_delete(self):
        self.as_admin()
        teacher_login = User.objects.create_user(
            username="sir", password="pw-long-enough", name="Sir", role=User.Role.TEACHER
        )
        Teacher.objects.create(name="Sir", kind="teacher", user=teacher_login)
        response = self.client.delete(f"/coaching/users/{teacher_login.public_id}")
        self.assertEqual(response.status_code, 400)
        self.assertTrue(User.objects.filter(pk=teacher_login.pk).exists())

    def test_unlinked_teacher_can_be_deleted(self):
        self.as_admin()
        teacher_login = User.objects.create_user(
            username="sir", password="pw-long-enough", name="Sir", role=User.Role.TEACHER
        )
        response = self.client.delete(f"/coaching/users/{teacher_login.public_id}")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(pk=teacher_login.pk).exists())
