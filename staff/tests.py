from datetime import date

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import User
from core.models import Module, Subscription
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
