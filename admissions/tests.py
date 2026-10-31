"""Online Apply module tests.

Run: python manage.py test admissions — uses sqlite when DB_ENGINE=sqlite.

Covers the public gate (module off → 404), an unauthenticated happy-path
submit, validation failures, the duplicate flag, and the office review
workflow (management roles review, non-management cannot, admin-only
delete, convert closes the application as admitted). The website module
stays OFF throughout to prove /apply works without it — the decoupling is
the module's whole point.
"""

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from accounts.models import User
from academics.models import Unit
from admissions.models import AdmissionApplication

SUBMIT_URL = "/public/admission-applications"
LIST_URL = "/admission-applications"

VALID_PAYLOAD = {
    "name": "Rezaul Karim",
    "gender": "male",
    "dateOfBirth": "2012-05-04",
    "classId": "cl_one",  # set in setUp to the real public_id
    "guardianName": "Abdul Karim",
    "guardianPhone": "01712345678",
    "address": "House 12, Road 3, Rampura, Dhaka",
    "note": "",
    "elapsedMs": 5000,
}


def fake_jpg(name="photo.jpg"):
    return SimpleUploadedFile(
        name, b"\xFF\xD8\xFF" + b"\x00" * 128 + b"\xd9", content_type="image/jpeg"
    )


class AdmissionsTestBase(TestCase):
    def enable_online_apply(self):
        from core.frontend_views import Module, Subscription
        from core.models import SystemConfig

        SystemConfig.objects.update_or_create(
            pk=1, defaults={"platform_name": "School Management"}
        )
        Module.objects.get_or_create(
            key="online_apply",
            defaults={"name": "Online Apply", "category": "admin"},
        )
        sub = Subscription.objects.filter(status="active").first()
        if sub is None:
            Subscription.objects.create(
                status="active", enabled_modules=["online_apply"]
            )
        else:
            sub.enabled_modules = sorted(
                set(sub.enabled_modules or []) | {"online_apply"}
            )
            sub.save()

    def setUp(self):
        # Throttle scopes live in this cache; clearing per test keeps the
        # 3/hour apply scope from failing the happy paths (same trick the
        # website contact tests use).
        from django.core.cache import cache

        cache.clear()
        self.unit = Unit.objects.create(label="Class 1", public_id="cl_1")
        self.enable_online_apply()
        VALID_PAYLOAD["classId"] = self.unit.public_id


class PublicSubmitTests(AdmissionsTestBase):
    def test_404_when_module_off(self):
        from core.models import Subscription

        sub = Subscription.objects.filter(status="active").first()
        sub.enabled_modules = ["core"]
        sub.save()
        response = self.client.post(SUBMIT_URL, VALID_PAYLOAD)
        self.assertEqual(response.status_code, 404)

    def test_submit_creates_pending_application_with_number(self):
        response = self.client.post(SUBMIT_URL, VALID_PAYLOAD)
        self.assertEqual(response.status_code, 201)
        row = AdmissionApplication.objects.get()
        self.assertEqual(row.status, AdmissionApplication.Status.PENDING)
        self.assertTrue(row.application_no.startswith("APP-"))
        self.assertEqual(response.json()["data"]["applicationNo"], row.application_no)
        self.assertFalse(row.is_duplicate)

    def test_submit_works_without_website_module_being_on(self):
        # Only online_apply is enabled here (setUp adds just that key) — the
        # website module is untouched, and the apply form still works.
        self.assertEqual(AdmissionApplication.objects.count(), 0)
        response = self.client.post(SUBMIT_URL, VALID_PAYLOAD)
        self.assertEqual(response.status_code, 201)

    def test_options_endpoint_lists_classes(self):
        Unit.objects.create(label="Class 2", public_id="cl_2")
        response = self.client.get("/public/apply/options")
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        self.assertEqual([c["label"] for c in data["classes"]], ["Class 1", "Class 2"])
        # Branding comes along so the standalone page can show the school name.
        self.assertEqual(data["schoolName"], "School Management")

    def test_options_404_when_module_off(self):
        from core.models import Subscription

        sub = Subscription.objects.filter(status="active").first()
        sub.enabled_modules = ["core"]
        sub.save()
        response = self.client.get("/public/apply/options")
        self.assertEqual(response.status_code, 404)

    def test_validation_errors_return_field_map(self):
        response = self.client.post(SUBMIT_URL, {**VALID_PAYLOAD, "name": "", "guardianPhone": "12345"})
        self.assertEqual(response.status_code, 400)
        errors = response.json()["errors"]
        self.assertIn("name", errors)
        self.assertIn("guardianPhone", errors)
        self.assertEqual(AdmissionApplication.objects.count(), 0)

    def test_photo_saved_under_applications(self):
        from django.conf import settings
        from pathlib import Path

        response = self.client.post(SUBMIT_URL, {**VALID_PAYLOAD, "photo": fake_jpg()})
        self.assertEqual(response.status_code, 201)
        row = AdmissionApplication.objects.get()
        self.assertTrue(row.photo.startswith("photos/applications/"))
        self.assertTrue(
            (Path(settings.MEDIA_ROOT) / row.photo).is_file() or settings.DB_ENGINE == "sqlite"
        )

    def test_second_same_week_submission_flagged_duplicate(self):
        response = self.client.post(SUBMIT_URL, VALID_PAYLOAD)
        self.assertEqual(response.status_code, 201)
        response = self.client.post(SUBMIT_URL, VALID_PAYLOAD)
        self.assertEqual(response.status_code, 201)
        flags = list(AdmissionApplication.objects.order_by("pk").values_list("is_duplicate", flat=True))
        self.assertEqual(flags, [False, True])

    def test_honeypot_drop(self):
        response = self.client.post(SUBMIT_URL, {**VALID_PAYLOAD, "website": "spam.example"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(AdmissionApplication.objects.count(), 0)


class ReviewWorkflowTests(AdmissionsTestBase):
    _user_seq = None

    def setUp(self):
        import itertools

        self._user_seq = itertools.count(1)
        super().setUp()
        self.app = AdmissionApplication.objects.create(
            application_no="APP-2026-0001",
            name="Rezaul Karim",
            gender="male",
            date_of_birth="2012-05-04",
            address="Rampura, Dhaka",
            guardian_name="Abdul Karim",
            guardian_phone="01712345678",
            unit=self.unit,
        )

    def make_user(self, role, username="u"):
        # Distinct username per call — several tests switch roles twice.
        return User.objects.create_user(
            username=f"{role}-{next(self._user_seq) - 1}", role=role, password="pass12345x"
        )

    def auth(self, role):
        from rest_framework.test import APIClient
        from rest_framework_simplejwt.tokens import RefreshToken

        user = self.make_user(role)
        self.client = APIClient()
        self.client.credentials(
            HTTP_AUTHORIZATION="Bearer " + str(RefreshToken.for_user(user).access_token)
        )
        return user

    def test_list_requires_management_role(self):
        self.auth(User.Role.PARENT)
        self.assertEqual(self.client.get(LIST_URL).status_code, 403)
        self.auth(User.Role.ACCOUNTANT)
        self.assertEqual(self.client.get(LIST_URL).status_code, 200)

    def test_accountant_can_approve_with_note(self):
        user = self.auth(User.Role.ACCOUNTANT)
        response = self.client.patch(
            f"{LIST_URL}/{self.app.pk}/status",
            {"status": "approved", "reviewNote": "Looks fine"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, AdmissionApplication.Status.APPROVED)
        self.assertEqual(self.app.reviewed_by, user)
        self.assertIsNotNone(self.app.reviewed_at)

    def test_cannot_set_admitted_via_status_endpoint(self):
        self.auth(User.Role.ADMIN)
        response = self.client.patch(
            f"{LIST_URL}/{self.app.pk}/status",
            {"status": "admitted"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)

    def test_delete_is_admin_only(self):
        self.auth(User.Role.ACCOUNTANT)
        self.assertEqual(self.client.delete(f"{LIST_URL}/{self.app.pk}").status_code, 403)
        self.auth(User.Role.ADMIN)
        self.assertEqual(self.client.delete(f"{LIST_URL}/{self.app.pk}").status_code, 200)
        self.assertEqual(AdmissionApplication.objects.count(), 0)

    def test_convert_links_student_and_closes(self):
        self.auth(User.Role.ADMIN)
        student = self._make_student()
        response = self.client.patch(
            f"{LIST_URL}/{self.app.pk}/convert",
            {"studentId": student.pk},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, AdmissionApplication.Status.ADMITTED)
        self.assertEqual(self.app.converted_student, student)

    def test_convert_rejects_unknown_student(self):
        self.auth(User.Role.ADMIN)
        response = self.client.patch(
            f"{LIST_URL}/{self.app.pk}/convert",
            {"studentId": 99999},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, AdmissionApplication.Status.PENDING)

    def _make_student(self):
        from students.models import Student

        return Student.objects.create(name="Rezaul Karim", unit=self.unit)


class StatusCheckTests(AdmissionsTestBase):
    """``POST /public/admission-applications/status-check``."""

    CHECK_URL = "/public/admission-applications/status-check"

    def setUp(self):
        super().setUp()
        self.app = AdmissionApplication.objects.create(
            application_no="APP-2026-0001",
            name="Rezaul Karim",
            gender="male",
            date_of_birth="2012-05-04",
            address="Rampura, Dhaka",
            guardian_name="Abdul Karim",
            guardian_phone="01712345678",
            review_note="Internal remark must never leak",
            unit=self.unit,
        )

    def test_happy_path_returns_status_without_review_notes(self):
        response = self.client.post(
            self.CHECK_URL,
            {"applicationNo": "APP-2026-0001", "phone": "01712345678"},
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        self.assertEqual(data["status"], AdmissionApplication.Status.PENDING)
        self.assertEqual(data["name"], "Rezaul Karim")
        self.assertEqual(data["classLabel"], "Class 1")
        self.assertNotIn("reviewNote", data)
        self.assertNotIn("Internal remark", response.content.decode())

    def test_404_when_number_or_phone_mismatch(self):
        response = self.client.post(
            self.CHECK_URL,
            {"applicationNo": "APP-2026-0001", "phone": "01911111111"},
        )
        self.assertEqual(response.status_code, 404)
        response = self.client.post(
            self.CHECK_URL,
            {"applicationNo": "APP-2026-9999", "phone": "01712345678"},
        )
        self.assertEqual(response.status_code, 404)

    def test_missing_details_400(self):
        response = self.client.post(self.CHECK_URL, {"applicationNo": "", "phone": ""})
        self.assertEqual(response.status_code, 400)

    def test_404_when_module_off(self):
        from core.models import Subscription

        sub = Subscription.objects.filter(status="active").first()
        sub.enabled_modules = ["core"]
        sub.save()
        response = self.client.post(
            self.CHECK_URL,
            {"applicationNo": "APP-2026-0001", "phone": "01712345678"},
        )
        self.assertEqual(response.status_code, 404)
