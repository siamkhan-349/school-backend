"""Single-student bill / advance-dues tests for the fee collect screen."""

from datetime import date

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import User
from academics.models import Section, Unit
from core.models import Module, Subscription
from core.schooltime import local_today
from finance.frontend_views import months_outstanding
from finance.models import FeeItem, Payment
from students.models import Student, StudentFee


def add_months(day, months):
    month_index = day.year * 12 + (day.month - 1) + months
    year, month = divmod(month_index, 12)
    return date(year, month + 1, 1)


class StudentBillApiTests(TestCase):
    def setUp(self):
        cache.clear()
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
        self.client = APIClient()
        self.admin = User.objects.create_user(
            "boss", "pw", name="Boss", role=User.Role.ADMIN
        )
        self.client.force_authenticate(self.admin)
        self.unit = Unit.objects.create(label="Class 6", public_id="cls_6")
        self.section = Section.objects.create(label="A", unit=self.unit)
        self.today = local_today()
        self.student = Student.objects.create(
            name="Nadia",
            unit=self.unit,
            section=self.section,
            roll="11",
            admission_date=date(self.today.year, self.today.month, 1),
        )
        self.monthly = FeeItem.objects.create(
            unit=self.unit,
            name="Monthly Fee",
            amount=1000,
            cycle_days=30,
        )

    def test_manual_bill_creates_a_row_and_updates_the_balance(self):
        response = self.client.post(
            "/fees/student-bill",
            {
                "studentId": str(self.student.pk),
                "name": "Exam Fee",
                "amount": 1250.5,
                "dueFor": "2026-10-15",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["data"]["source"], "manual")
        self.student.refresh_from_db()
        self.assertEqual(float(self.student.total_amount), 1250.5)
        self.assertEqual(float(self.student.due_amount), 1250.5)
        row = self.student.fee_breakdown.get()
        self.assertEqual(row.fee_name, "Exam Fee")
        self.assertEqual(str(row.due_for), "2026-10-15")

    def test_manual_bill_rejects_duplicates_and_non_positive_amounts(self):
        payload = {
            "studentId": str(self.student.pk),
            "name": "Exam Fee",
            "amount": 500,
            "dueFor": "2026-10-15",
        }
        first = self.client.post("/fees/student-bill", payload, format="json")
        self.assertEqual(first.status_code, 201, first.data)

        duplicate = self.client.post("/fees/student-bill", payload, format="json")
        self.assertEqual(duplicate.status_code, 400, duplicate.data)

        zero = self.client.post(
            "/fees/student-bill",
            {"studentId": str(self.student.pk), "name": "Fine", "amount": 0},
            format="json",
        )
        self.assertEqual(zero.status_code, 400, zero.data)

        negative = self.client.post(
            "/fees/student-bill",
            {"studentId": str(self.student.pk), "name": "Fine", "amount": -10},
            format="json",
        )
        self.assertEqual(negative.status_code, 400, negative.data)
        self.assertEqual(self.student.fee_breakdown.count(), 1)

    def test_advance_dues_creates_future_rows_once(self):
        until = add_months(self.today, 2).strftime("%Y-%m")
        payload = {"studentId": str(self.student.pk), "until": until}

        first = self.client.post("/fees/advance-dues", payload, format="json")

        self.assertEqual(first.status_code, 201, first.data)
        self.assertEqual(first.data["data"]["created"], 3)
        self.student.refresh_from_db()
        self.assertEqual(self.student.fee_breakdown.count(), 3)
        self.assertEqual(float(self.student.total_amount), 3000)
        self.assertEqual(float(self.student.due_amount), 3000)
        due_dates = sorted(
            row.due_for for row in self.student.fee_breakdown.all()
        )
        self.assertEqual(
            due_dates,
            [
                add_months(self.today, offset) for offset in (0, 1, 2)
            ],
        )

        second = self.client.post("/fees/advance-dues", payload, format="json")
        self.assertEqual(second.status_code, 200, second.data)
        self.assertEqual(second.data["data"]["created"], 0)
        self.student.refresh_from_db()
        self.assertEqual(self.student.fee_breakdown.count(), 3)
        self.assertEqual(float(self.student.total_amount), 3000)

    def test_advance_dues_requires_a_recurring_catalog_fee(self):
        FeeItem.objects.filter(pk=self.monthly.pk).update(cycle_days=0)
        response = self.client.post(
            "/fees/advance-dues",
            {
                "studentId": str(self.student.pk),
                "until": add_months(self.today, 2).strftime("%Y-%m"),
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(self.student.fee_breakdown.count(), 0)


class MonthsOutstandingTests(TestCase):
    def setUp(self):
        self.unit = Unit.objects.create(label="Class 7", public_id="cls_7")
        self.student = Student.objects.create(
            name="Mina", unit=self.unit, roll="7"
        )
        for due_for in (
            date(2026, 8, 1),
            date(2026, 9, 1),
            date(2026, 10, 1),
        ):
            StudentFee.objects.create(
                student=self.student,
                fee_type="Monthly Fee",
                fee_name="Monthly Fee",
                amount=1800,
                due_for=due_for,
                source=StudentFee.Source.CYCLE,
            )

    def _set_paid(self, paid):
        self.student.total_amount = 5400
        self.student.paid_amount = paid
        self.student.due_amount = 5400 - paid
        self.student.save(
            update_fields=["total_amount", "paid_amount", "due_amount"]
        )

    def test_legacy_whole_receipt_pays_oldest_month_first(self):
        Payment.objects.create(
            student=self.student,
            fee_type="Monthly Fee",
            amount=3600,
            paid=3600,
            status=Payment.Status.PAID,
            payment_date=date(2026, 9, 5),
            receipt_number="RCP-OLD-1",
        )
        self._set_paid(3600)

        self.assertEqual(
            months_outstanding(self.student, ["2026-08", "2026-09"]), 0
        )
        self.assertEqual(months_outstanding(self.student, ["2026-10"]), 1800)

    def test_receipt_under_an_old_head_label_clears_a_fully_paid_student(self):
        Payment.objects.create(
            student=self.student,
            fee_type="Tuition Fee",
            amount=5400,
            paid=5400,
            status=Payment.Status.PAID,
            payment_date=date(2026, 10, 5),
            receipt_number="RCP-OLD-2",
        )
        self._set_paid(5400)

        self.assertEqual(months_outstanding(self.student, ["2026-10"]), 0)
