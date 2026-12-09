import os
from datetime import date
from unittest.mock import patch

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import User
from core.models import Module, Subscription
from core.object_storage import StorageUnavailable
from staff.models import Leave, Teacher


class LeaveScopeTests(TestCase):
    """Leave reads follow the screen's audience (session 11 / H17 F3).

    Management sees every request, a teacher only their own record, and the
    parent portal nothing at all — a leave note is the office's business.
    """

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        Subscription.objects.all().delete()
        Module.objects.all().delete()
        Module.objects.create(
            key="payroll", name="Payroll",
            category=Module.Category.ACADEMIC, status=Module.Status.ACTIVE,
        )
        Subscription.objects.create(
            status=Subscription.Status.ACTIVE, enabled_modules=["core", "payroll"]
        )

        self.admin = User.objects.create_user(
            "boss", "pw", name="Boss", role=User.Role.ADMIN
        )
        self.teacher_user = User.objects.create_user(
            "t-one", "pw", name="T One", role=User.Role.TEACHER
        )
        self.teacher = Teacher.objects.create(name="T One", user=self.teacher_user)
        self.other = Teacher.objects.create(name="T Two")
        self.parent = User.objects.create_user(
            "mum", "pw", name="Mum", role=User.Role.PARENT
        )

        self.own = Leave.objects.create(
            teacher=self.teacher, type=Leave.Type.SICK,
            start_date=date(2098, 1, 5), end_date=date(2098, 1, 6), note="mine",
        )
        self.foreign = Leave.objects.create(
            teacher=self.other, type=Leave.Type.CASUAL,
            start_date=date(2098, 1, 7), end_date=date(2098, 1, 7), note="theirs",
        )

    def test_teacher_reads_only_their_own_leaves(self):
        self.client.force_authenticate(self.teacher_user)

        response = self.client.get("/leaves")

        self.assertEqual(response.status_code, 200, response.data)
        ids = [row["id"] for row in response.data["data"]["items"]]
        self.assertEqual(ids, [self.own.public_id])

    def test_teacher_cannot_name_their_way_to_another_teacher(self):
        self.client.force_authenticate(self.teacher_user)

        response = self.client.get("/leaves", {"teacherId": self.other.public_id})

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["data"]["items"], [])

    def test_parent_portal_is_refused(self):
        self.client.force_authenticate(self.parent)

        self.assertEqual(self.client.get("/leaves").status_code, 403)

    def test_management_still_reads_everyone(self):
        self.client.force_authenticate(self.admin)

        response = self.client.get("/leaves")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(len(response.data["data"]["items"]), 2)


class TeacherUploadTests(TestCase):
    """Teacher file uploads: media links resolve, and a broken store is a 503."""

    def setUp(self):
        cache.clear()
        Subscription.objects.all().delete()
        Module.objects.all().delete()
        Module.objects.create(
            key="staff", name="Staff",
            category=Module.Category.ACADEMIC, status=Module.Status.ACTIVE,
        )
        Subscription.objects.create(
            status=Subscription.Status.ACTIVE, enabled_modules=["core", "staff"]
        )

        self.admin = User.objects.create_user(
            "uploader", "pw", name="Uploader", role=User.Role.ADMIN
        )
        self.teacher = Teacher.objects.create(
            name="Doc Holder",
            extra={
                "schemaVersion": 1,
                "documents": [
                    {
                        "category": "cv",
                        "title": "CV",
                        "path": "documents/teachers/cv.pdf",
                        "date": "",
                    }
                ],
            },
        )
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def test_detail_resolves_document_url(self):
        with patch.dict(os.environ, {"MEDIA_STORAGE": "0"}):
            response = self.client.get(f"/teachers/{self.teacher.public_id}")

        self.assertEqual(response.status_code, 200, response.data)
        row = response.data["data"]["extra"]["documents"][0]
        self.assertEqual(row["url"], "/media/documents/teachers/cv.pdf")

    def test_document_upload_storage_failure_is_503(self):
        upload = SimpleUploadedFile(
            "cv.pdf", b"%PDF-1.4\n%%EOF\n", content_type="application/pdf"
        )
        with patch(
            "staff.frontend_views.save_document",
            side_effect=StorageUnavailable("The server could not save this file."),
        ):
            response = self.client.post(
                f"/teachers/{self.teacher.public_id}/document",
                {"document": upload, "category": "cv"},
                format="multipart",
            )

        self.assertEqual(response.status_code, 503, response.data)
        self.assertFalse(response.data["success"])
        self.assertIn("could not save", response.data["message"])

    def test_teacher_email_is_saved_and_returned(self):
        response = self.client.patch(
            f"/teachers/{self.teacher.public_id}",
            {"email": "doc.holder@example.com"},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.teacher.refresh_from_db()
        self.assertEqual(self.teacher.email, "doc.holder@example.com")
        self.assertEqual(response.data["data"]["email"], "doc.holder@example.com")

    def test_national_id_document_category_is_kept(self):
        with patch.dict(os.environ, {"MEDIA_STORAGE": "0"}):
            response = self.client.patch(
                f"/teachers/{self.teacher.public_id}",
                {
                    "extra": {
                        "documents": [
                            {
                                "category": "national_id",
                                "title": "National ID card",
                                "path": "documents/teachers/nid.pdf",
                                "date": "",
                            }
                        ]
                    }
                },
                format="json",
            )

        self.assertEqual(response.status_code, 200, response.data)
        row = response.data["data"]["extra"]["documents"][0]
        self.assertEqual(row["category"], "national_id")
        self.assertEqual(row["url"], "/media/documents/teachers/nid.pdf")

    def test_photo_upload_storage_failure_is_503(self):
        upload = SimpleUploadedFile(
            "me.png",
            b"\x89PNG\r\n\x1a\n" + b"0" * 16,
            content_type="image/png",
        )
        with patch(
            "staff.frontend_views.save_photo",
            side_effect=StorageUnavailable("The server could not save this file."),
        ):
            response = self.client.post(
                f"/teachers/{self.teacher.public_id}/photo",
                {"photo": upload},
                format="multipart",
            )

        self.assertEqual(response.status_code, 503, response.data)
        self.assertFalse(response.data["success"])
