"""Online Apply module tests.

Run: python manage.py test admissions — uses sqlite when DB_ENGINE=sqlite.

Covers the public gate (module off → 404), an unauthenticated happy-path
submit, validation failures, the duplicate flag, and the office review
workflow (management roles review, non-management cannot, admin-only
delete, convert closes the application as admitted). The website module
stays OFF throughout to prove /apply works without it — the decoupling is
the module's whole point.
"""

import json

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


def fake_pdf(name="certificate.pdf"):
    return SimpleUploadedFile(
        name, b"%PDF-1.4\n%fake certificate\n", content_type="application/pdf"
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
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from django.test import override_settings

        # Keep the test upload on a temp disk folder — never the configured
        # object-storage bucket.
        with tempfile.TemporaryDirectory() as media_root:
            with patch.dict(os.environ, {"MEDIA_STORAGE": ""}), override_settings(
                MEDIA_ROOT=Path(media_root)
            ):
                response = self.client.post(
                    SUBMIT_URL, {**VALID_PAYLOAD, "photo": fake_jpg()}
                )
            self.assertEqual(response.status_code, 201)
            row = AdmissionApplication.objects.get()
            self.assertTrue(row.photo.startswith("photos/applications/"))
            self.assertTrue((Path(media_root) / row.photo).is_file())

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

    def _nested_payload(self, **profile_overrides):
        profile = {
            "dateOfBirth": "2012-05-04",
            "bloodGroup": "B+",
            "nationality": "Bangladeshi",
            "presentAddress": "House 1, Road 2, Dhanmondi, Dhaka",
            "permanentAddress": "Village X, Comilla",
            "father": {
                "name": "Abdul Karim",
                "occupation": "Service",
                "phone": "+880 1712-345678",
            },
            "mother": {
                "name": "Rahima Begum",
                "occupation": "Housewife",
                "phone": "01812345678",
            },
            "guardian": {
                "name": "Uncle Karim",
                "relationship": "Uncle",
                "phone": "01912345678",
                "altPhone": "01512345678",
            },
            "primaryPhone": "father",
        }
        profile.update(profile_overrides)
        extra = {
            "previousInstitute": {
                "name": "Dhanmondi High School",
                "address": "Dhanmondi, Dhaka",
            }
        }
        return {
            "name": "Rezaul Karim",
            "gender": "male",
            "classId": self.unit.public_id,
            "profile": json.dumps(profile),
            "extra": json.dumps(extra),
            "elapsedMs": 5000,
        }

    def test_nested_profile_and_extra_are_saved(self):
        from admissions.serializers import application_data

        response = self.client.post(SUBMIT_URL, self._nested_payload())
        self.assertEqual(response.status_code, 201)
        row = AdmissionApplication.objects.get()
        self.assertEqual(row.profile["father"]["phone"], "01712345678")
        self.assertEqual(row.profile["mother"]["phone"], "01812345678")
        self.assertEqual(row.profile["guardian"]["phone"], "01912345678")
        self.assertEqual(row.profile["guardian"]["relationship"], "Uncle")
        self.assertEqual(row.profile["guardian"]["altPhone"], "01512345678")
        self.assertEqual(row.profile["nationality"], "Bangladeshi")
        self.assertEqual(row.profile["permanentAddress"], "Village X, Comilla")
        self.assertEqual(row.profile["primaryPhone"], "father")
        self.assertEqual(row.extra["previousInstitute"]["name"], "Dhanmondi High School")
        self.assertEqual(row.extra["previousInstitute"]["address"], "Dhanmondi, Dhaka")
        # Flat mirrors keep legacy tooling/search/status working.
        self.assertEqual(row.guardian_name, "Uncle Karim")
        self.assertEqual(row.guardian_phone, "01712345678")
        self.assertEqual(row.guardian_phone2, "01512345678")
        self.assertEqual(row.address, "House 1, Road 2, Dhanmondi, Dhaka")
        self.assertEqual(row.institute_name, "Dhanmondi High School")
        self.assertEqual(row.blood_group, "B+")
        data = application_data(row)
        self.assertEqual(data["guardianPhone"], "01712345678")
        self.assertEqual(data["profile"]["guardian"]["phone"], "01912345678")
        self.assertEqual(data["profile"]["primaryPhone"], "father")
        self.assertEqual(data["extra"]["previousInstitute"]["address"], "Dhanmondi, Dhaka")

    def test_selected_primary_phone_is_used_for_status_check(self):
        response = self.client.post(SUBMIT_URL, self._nested_payload())
        self.assertEqual(response.status_code, 201)
        application_no = response.json()["data"]["applicationNo"]
        check_url = "/public/admission-applications/status-check"
        # Primary tick was father's number.
        ok_res = self.client.post(
            check_url, {"applicationNo": application_no, "phone": "01712345678"}
        )
        self.assertEqual(ok_res.status_code, 200)
        miss_res = self.client.post(
            check_url, {"applicationNo": application_no, "phone": "01912345678"}
        )
        self.assertEqual(miss_res.status_code, 404)

    def test_nested_invalid_phone_returns_field_error(self):
        payload = self._nested_payload(
            father={"name": "Abdul", "occupation": "", "phone": "12345"}
        )
        response = self.client.post(SUBMIT_URL, payload)
        self.assertEqual(response.status_code, 400)
        self.assertIn("fatherPhone", response.json()["errors"])
        self.assertEqual(AdmissionApplication.objects.count(), 0)

    def test_malformed_profile_json_rejected(self):
        response = self.client.post(
            SUBMIT_URL, {**VALID_PAYLOAD, "profile": "{not json"}
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("profile", response.json()["errors"])
        self.assertEqual(AdmissionApplication.objects.count(), 0)

    def _extra_payload(self, extra_overrides=None):
        payload = self._nested_payload()
        extra = json.loads(payload["extra"])
        extra["academicRecords"] = [
            {
                "exam": "SSC",
                "institution": "Dhanmondi High School",
                "board": "Dhaka",
                "year": "2024",
                "roll": "123456",
                "result": "5.00",
            }
        ]
        extra["documents"] = [
            {
                "category": "birth_certificate",
                "title": "Birth certificate",
                "date": "2024-01-02",
            }
        ]
        if extra_overrides:
            extra.update(extra_overrides)
        payload["extra"] = json.dumps(extra)
        return payload

    def test_academic_records_and_documents_saved_with_uploads(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from django.test import override_settings

        from admissions.serializers import application_data

        with tempfile.TemporaryDirectory() as media_root:
            with patch.dict(
                os.environ, {"MEDIA_STORAGE": "", "MEDIA_PUBLIC_BASE": ""}
            ), override_settings(MEDIA_ROOT=Path(media_root)):
                response = self.client.post(
                    SUBMIT_URL,
                    {
                        **self._extra_payload(),
                        "recordFile_0": fake_pdf("marks.pdf"),
                        "documentFile_0": fake_pdf("birth.pdf"),
                    },
                )
                self.assertEqual(response.status_code, 201, response.content)
                row = AdmissionApplication.objects.get()
                record = row.extra["academicRecords"][0]
                document = row.extra["documents"][0]
                self.assertEqual(record["exam"], "SSC")
                self.assertTrue(record["document"].startswith("documents/applications/"))
                self.assertTrue((Path(media_root) / record["document"]).is_file())
                self.assertEqual(document["category"], "birth_certificate")
                self.assertTrue(document["path"].startswith("documents/applications/"))
                self.assertTrue((Path(media_root) / document["path"]).is_file())
                data = application_data(row)
                self.assertIn(
                    record["document"], data["extra"]["academicRecords"][0]["url"]
                )
                self.assertIn(
                    document["path"], data["extra"]["documents"][0]["url"]
                )

    def test_client_supplied_media_paths_are_dropped(self):
        payload = self._extra_payload(
            {
                "academicRecords": [
                    {
                        "exam": "SSC",
                        "document": "documents/students/someone-else.pdf",
                    }
                ],
                "documents": [
                    {
                        "category": "other",
                        "title": "My paper",
                        "path": "documents/students/someone-else.pdf",
                    }
                ],
            }
        )
        response = self.client.post(SUBMIT_URL, payload)
        self.assertEqual(response.status_code, 201)
        row = AdmissionApplication.objects.get()
        self.assertEqual(row.extra["academicRecords"][0]["document"], "")
        self.assertEqual(row.extra["documents"][0]["path"], "")

    def test_invalid_document_upload_rejected_and_partial_files_cleaned(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from django.test import override_settings

        bad_file = SimpleUploadedFile(
            "virus.exe", b"MZ-not-a-document", content_type="application/octet-stream"
        )
        with tempfile.TemporaryDirectory() as media_root:
            with patch.dict(
                os.environ, {"MEDIA_STORAGE": "", "MEDIA_PUBLIC_BASE": ""}
            ), override_settings(MEDIA_ROOT=Path(media_root)):
                response = self.client.post(
                    SUBMIT_URL,
                    {
                        **self._extra_payload(),
                        "recordFile_0": fake_pdf("marks.pdf"),
                        "documentFile_0": bad_file,
                    },
                )
            self.assertEqual(response.status_code, 400)
            self.assertIn("documentFile_0", response.json()["errors"])
            self.assertEqual(AdmissionApplication.objects.count(), 0)
            leftovers = [
                p for p in Path(media_root).rglob("*") if p.is_file()
            ]
            self.assertEqual(leftovers, [])

    def test_invalid_photo_rejected_and_uploaded_documents_cleaned(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from django.test import override_settings

        bad_photo = SimpleUploadedFile(
            "photo.exe", b"MZ-not-an-image", content_type="application/octet-stream"
        )
        with tempfile.TemporaryDirectory() as media_root:
            with patch.dict(
                os.environ, {"MEDIA_STORAGE": "", "MEDIA_PUBLIC_BASE": ""}
            ), override_settings(MEDIA_ROOT=Path(media_root)):
                response = self.client.post(
                    SUBMIT_URL,
                    {
                        **self._extra_payload(),
                        "recordFile_0": fake_pdf("marks.pdf"),
                        "documentFile_0": fake_pdf("birth.pdf"),
                        "photo": bad_photo,
                    },
                )
            self.assertEqual(response.status_code, 400)
            self.assertIn("photo", response.json()["errors"])
            self.assertEqual(AdmissionApplication.objects.count(), 0)
            leftovers = [p for p in Path(media_root).rglob("*") if p.is_file()]
            self.assertEqual(leftovers, [])

    def test_invalid_document_date_returns_extra_error(self):
        payload = self._extra_payload(
            {
                "documents": [
                    {
                        "category": "birth_certificate",
                        "title": "Birth certificate",
                        "date": "2024-13-99",
                    }
                ]
            }
        )
        response = self.client.post(SUBMIT_URL, payload)
        self.assertEqual(response.status_code, 400)
        self.assertIn("extra", response.json()["errors"])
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

    def test_detail_includes_profile_extra_with_legacy_fallback(self):
        self.auth(User.Role.ADMIN)
        self.app.address = "Rampura, Dhaka"
        self.app.institute_name = "Old School"
        self.app.blood_group = "A+"
        self.app.guardian_phone2 = "01812345678"
        self.app.save()
        response = self.client.get(f"{LIST_URL}/{self.app.pk}")
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        self.assertEqual(data["profile"]["guardian"]["name"], "Abdul Karim")
        self.assertEqual(data["profile"]["guardian"]["phone"], "01712345678")
        self.assertEqual(data["profile"]["guardian"]["altPhone"], "01812345678")
        self.assertEqual(data["profile"]["primaryPhone"], "guardian")
        self.assertEqual(data["profile"]["presentAddress"], "Rampura, Dhaka")
        self.assertEqual(data["profile"]["bloodGroup"], "A+")
        self.assertEqual(data["extra"]["previousInstitute"]["name"], "Old School")
        self.assertEqual(data["guardianPhone"], "01712345678")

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
