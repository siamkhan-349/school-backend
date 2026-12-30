"""Ad-hoc ExtraFee tests.

An extra fee is the exam/tour/picnic charge that appears after admission.
It must reach exactly the active students in its scope, be safe to apply
again when new students join, and be reversible until a receipt mentions
it. These tests pin the API contract and the student balance updates.
"""

from datetime import date
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import User
from academics.models import Department, Section, Unit
from core.models import Module, Subscription
from finance.models import ExtraFee, FeeItem, Payment
from students.models import Student, StudentFee


class ExtraFeeTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        Subscription.objects.all().delete()
        Module.objects.all().delete()
        Module.objects.create(
            key="core",
            name="Admin Core",
            category=Module.Category.ACADEMIC,
            status=Module.Status.ACTIVE,
        )
        Module.objects.create(
            key="payment",
            name="Payment Receive",
            category=Module.Category.FINANCE,
            status=Module.Status.ACTIVE,
        )
        Subscription.objects.create(
            status=Subscription.Status.ACTIVE, enabled_modules=["core", "payment"]
        )
        self.admin = User.objects.create_user(
            "boss", "pw", name="Boss", role=User.Role.ADMIN
        )
        self.client.force_authenticate(self.admin)

        self.class_six = Unit.objects.create(label="Class 6", public_id="cls_6")
        self.class_seven = Unit.objects.create(label="Class 7", public_id="cls_7")
        self.science = Department.objects.create(
            label="Science", unit=self.class_six
        )
        self.section_a = Section.objects.create(label="A", unit=self.class_six)
        self.section_b = Section.objects.create(label="B", unit=self.class_six)
        self.other_section = Section.objects.create(label="A", unit=self.class_seven)

        self.asha = Student.objects.create(
            name="Asha",
            unit=self.class_six,
            department=self.science,
            section=self.section_a,
            roll=1,
            status=Student.Status.ACTIVE,
        )
        self.babul = Student.objects.create(
            name="Babul",
            unit=self.class_six,
            section=self.section_b,
            roll=2,
            status=Student.Status.ACTIVE,
        )
        self.chitra = Student.objects.create(
            name="Chitra",
            unit=self.class_seven,
            section=self.other_section,
            roll=1,
            status=Student.Status.ACTIVE,
        )
        self.inactive = Student.objects.create(
            name="Inactive",
            unit=self.class_six,
            roll=3,
            status=Student.Status.INACTIVE,
        )

    def create_fee(self, **overrides):
        payload = {
            "name": "Annual Exam Fee",
            "amount": 500,
            "classId": self.class_six.public_id,
            "applyNow": True,
        }
        payload.update(overrides)
        return self.client.post("/fees/extra", payload, format="json")

    def test_class_scope_charges_only_active_students_in_that_class(self):
        response = self.create_fee()

        self.assertEqual(response.status_code, 201, response.data)
        fee = ExtraFee.objects.get()
        self.assertEqual(fee.status, ExtraFee.Status.APPLIED)
        self.assertEqual(response.data["data"]["studentCount"], 2)
        self.assertEqual(
            set(
                StudentFee.objects.filter(extra_fee=fee).values_list(
                    "student_id", flat=True
                )
            ),
            {self.asha.pk, self.babul.pk},
        )
        self.asha.refresh_from_db()
        self.babul.refresh_from_db()
        self.assertEqual(self.asha.total_amount, Decimal("500"))
        self.assertEqual(self.asha.due_amount, Decimal("500"))
        self.assertEqual(self.babul.total_amount, Decimal("500"))
        self.assertEqual(
            list(
                StudentFee.objects.filter(extra_fee=fee)
                .values_list("source", flat=True)
                .distinct()
            ),
            [StudentFee.Source.MANUAL],
        )

    def test_whole_school_scope_charges_every_active_student(self):
        response = self.create_fee(classId="")

        self.assertEqual(response.status_code, 201, response.data)
        fee = ExtraFee.objects.get()
        self.assertEqual(fee.unit_id, None)
        self.assertEqual(response.data["data"]["studentCount"], 3)

    def test_section_scope_charges_only_that_section(self):
        response = self.create_fee(sectionId=self.section_a.public_id)

        self.assertEqual(response.status_code, 201, response.data)
        fee = ExtraFee.objects.get()
        self.assertEqual(
            list(
                StudentFee.objects.filter(extra_fee=fee).values_list(
                    "student_id", flat=True
                )
            ),
            [self.asha.pk],
        )

    def test_apply_again_adds_only_new_students(self):
        first = self.create_fee(applyNow=False)
        self.assertEqual(first.status_code, 201, first.data)
        fee = ExtraFee.objects.get()
        self.assertEqual(fee.status, ExtraFee.Status.DRAFT)
        self.assertFalse(StudentFee.objects.filter(extra_fee=fee).exists())

        applied = self.client.post(f"/fees/extra/{fee.public_id}/apply")
        self.assertEqual(applied.status_code, 200, applied.data)
        self.assertEqual(applied.data["data"]["created"], 2)

        newcomer = Student.objects.create(
            name="Dilip",
            unit=self.class_six,
            roll=4,
            status=Student.Status.ACTIVE,
        )
        again = self.client.post(f"/fees/extra/{fee.public_id}/apply")

        self.assertEqual(again.status_code, 200, again.data)
        self.assertEqual(again.data["data"]["created"], 1)
        self.assertEqual(again.data["data"]["skipped"], 2)
        newcomer.refresh_from_db()
        self.assertEqual(newcomer.total_amount, Decimal("500"))

    def test_preview_counts_the_scope(self):
        response = self.client.get(
            "/fees/extra/preview",
            {"classId": self.class_six.public_id},
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["data"]["students"], 2)

    def test_department_and_section_must_belong_to_the_class(self):
        response = self.create_fee(sectionId=self.other_section.public_id)

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("Section does not belong", response.data["message"])

    def test_duplicate_extra_fee_name_is_rejected(self):
        self.create_fee()
        response = self.create_fee()

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("already exists", response.data["message"])

    def test_name_used_by_a_standard_fee_is_rejected(self):
        FeeItem.objects.create(
            unit=self.class_six, name="Exam Fee", amount=100
        )

        response = self.create_fee(name="Exam Fee")

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("standard fee", response.data["message"])

    def test_revert_removes_dues_and_restores_student_totals(self):
        self.create_fee()
        fee = ExtraFee.objects.get()

        response = self.client.post(f"/fees/extra/{fee.public_id}/revert")

        self.assertEqual(response.status_code, 200, response.data)
        fee.refresh_from_db()
        self.assertEqual(fee.status, ExtraFee.Status.CANCELLED)
        self.assertFalse(StudentFee.objects.filter(extra_fee=fee).exists())
        self.asha.refresh_from_db()
        self.assertEqual(self.asha.total_amount, Decimal("0"))
        self.assertEqual(self.asha.due_amount, Decimal("0"))

    def test_revert_is_blocked_once_a_receipt_names_the_fee(self):
        self.create_fee()
        fee = ExtraFee.objects.get()
        Payment.objects.create(
            student=self.asha,
            fee_type=fee.name,
            amount=500,
            paid=500,
            due=0,
            status=Payment.Status.PAID,
            payment_date=date(2026, 1, 10),
            receipt_number="R-001",
        )

        response = self.client.post(f"/fees/extra/{fee.public_id}/revert")

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("receipt", response.data["message"].lower())
        self.assertTrue(StudentFee.objects.filter(extra_fee=fee).exists())

    def test_revert_is_blocked_by_a_breakdown_only_receipt(self):
        self.create_fee()
        fee = ExtraFee.objects.get()
        Payment.objects.create(
            student=self.asha,
            fee_type="Mixed Receipt",
            amount=500,
            paid=500,
            due=0,
            status=Payment.Status.PAID,
            payment_date=date(2026, 1, 11),
            receipt_number="R-BD-1",
            breakdown=[
                {"feeName": "Annual Exam Fee", "feeType": "manual", "amount": 500}
            ],
        )

        response = self.client.post(f"/fees/extra/{fee.public_id}/revert")

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("receipt", response.data["message"].lower())
        self.assertTrue(StudentFee.objects.filter(extra_fee=fee).exists())

    def test_revert_is_not_blocked_by_a_breakdown_substring_match(self):
        self.create_fee()
        fee = ExtraFee.objects.get()
        Payment.objects.create(
            student=self.asha,
            fee_type="Other",
            amount=500,
            paid=500,
            due=0,
            status=Payment.Status.PAID,
            payment_date=date(2026, 1, 12),
            receipt_number="R-BD-2",
            breakdown=[
                {
                    "feeName": "Annual Exam Fee Partial",
                    "feeType": "manual",
                    "amount": 500,
                }
            ],
        )

        response = self.client.post(f"/fees/extra/{fee.public_id}/revert")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(StudentFee.objects.filter(extra_fee=fee).exists())

    def test_revert_is_blocked_by_breakdown_when_the_name_has_quotes(self):
        self.create_fee(name='Sports "Day" Fee')
        fee = ExtraFee.objects.get()
        Payment.objects.create(
            student=self.asha,
            fee_type="Mixed Receipt",
            amount=500,
            paid=500,
            due=0,
            status=Payment.Status.PAID,
            payment_date=date(2026, 1, 13),
            receipt_number="R-BD-3",
            breakdown=[
                {
                    "feeName": 'Sports "Day" Fee',
                    "feeType": "manual",
                    "amount": 500,
                }
            ],
        )

        response = self.client.post(f"/fees/extra/{fee.public_id}/revert")

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("receipt", response.data["message"].lower())
        self.assertTrue(StudentFee.objects.filter(extra_fee=fee).exists())
