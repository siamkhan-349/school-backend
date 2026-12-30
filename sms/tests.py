"""SMS send tests: quota transaction, rendered record variables, bulk writes."""

from datetime import date
from decimal import Decimal

from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from accounts.models import User
from academics.models import Unit
from attendance.models import StudentAttendance
from core.models import Module, Subscription
from finance.models import Payment
from sms.models import SmsBalance, SmsMessage, SmsTemplate
from students.models import Guardian, Student


class SmsSendTests(TestCase):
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
        Subscription.objects.create(
            status=Subscription.Status.ACTIVE, enabled_modules=["core"]
        )
        self.admin = User.objects.create_user(
            "boss", "pw", name="Boss", role=User.Role.ADMIN
        )
        self.client.force_authenticate(self.admin)
        self.unit = Unit.objects.create(label="Class 9", public_id="cls_9")

    def make_student(self, name, roll, phone="01700000001", **extra):
        student = Student.objects.create(
            name=name,
            unit=self.unit,
            roll=roll,
            total_amount=Decimal("500"),
            paid_amount=Decimal("100"),
            due_amount=Decimal("400"),
            **extra,
        )
        if phone:
            Guardian.objects.create(student=student, name="Guardian", phone=phone)
        return student

    def make_template(self, body):
        return SmsTemplate.objects.create(
            name="Custom notice", type=SmsTemplate.Type.OTHERS, body=body
        )

    def test_send_creates_messages_with_record_variables_and_updates_balance(self):
        student = self.make_student("Asha", 7)
        Guardian.objects.filter(student=student).update(phone="01711111111")
        StudentAttendance.objects.create(
            student=student,
            unit=self.unit,
            date=date(2026, 12, 1),
            status=StudentAttendance.Status.ABSENT,
        )
        StudentAttendance.objects.create(
            student=student,
            unit=self.unit,
            date=date(2026, 12, 5),
            status=StudentAttendance.Status.ABSENT,
        )
        Payment.objects.create(
            student=student,
            fee_type="Old Fee",
            amount=100,
            paid=50,
            due=50,
            status=Payment.Status.PARTIAL,
            payment_date=date(2026, 12, 1),
            receipt_number="R-OLD",
        )
        Payment.objects.create(
            student=student,
            fee_type="Monthly Fee",
            amount=300,
            paid=300,
            due=0,
            status=Payment.Status.PAID,
            payment_date=date(2026, 12, 10),
            receipt_number="R-NEW",
        )
        template = self.make_template(
            "{{studentName}} ({{roll}}, {{className}}): due {{dueAmount}}, "
            "absent {{absentDate}}, {{feeName}} paid {{paidAmount}}"
        )
        balance = SmsBalance.objects.create(total=10, used=3)

        response = self.client.post(
            "/sms/bulk",
            {
                "templateId": template.public_id,
                "recipients": [
                    {
                        "recipientId": str(student.pk),
                        "recipientType": "guardian",
                    }
                ],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        data = response.data["data"]
        self.assertEqual(data["sent"], 1)
        self.assertEqual(data["failed"], [])
        self.assertEqual(
            data["balance"], {"total": 10, "used": 4, "remaining": 6}
        )
        self.assertEqual(
            data["created"][0]["message"],
            "Asha (7, Class 9): due 150, absent 2026-12-05, Monthly Fee paid 300",
        )
        self.assertEqual(data["created"][0]["phone"], "01711111111")
        message = SmsMessage.objects.get()
        self.assertEqual(message.status, SmsMessage.Status.SENT)
        self.assertIsNotNone(message.sent_at)
        self.assertEqual(message.template_name, template.name)
        self.assertEqual(message.recipient_id, str(student.pk))
        balance.refresh_from_db()
        self.assertEqual(balance.used, 4)

    def test_send_refuses_the_whole_send_when_balance_is_short(self):
        first = self.make_student("Asha", 1)
        second = self.make_student("Rahim", 2)
        template = self.make_template("Hello {{studentName}}")
        balance = SmsBalance.objects.create(total=2, used=1)

        response = self.client.post(
            "/sms/bulk",
            {
                "templateId": template.public_id,
                "recipients": [
                    {"recipientId": str(first.pk)},
                    {"recipientId": str(second.pk)},
                ],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("needs 2", response.data["message"])
        self.assertIn("only 1", response.data["message"])
        self.assertFalse(SmsMessage.objects.exists())
        balance.refresh_from_db()
        self.assertEqual(balance.used, 1)

    def test_quota_only_counts_recipients_with_a_phone(self):
        with_phone = self.make_student("Asha", 1, phone="01700000001")
        no_phone = self.make_student("Rahim", 2, phone="")
        template = self.make_template("Hello {{studentName}}")
        balance = SmsBalance.objects.create(total=1, used=0)

        response = self.client.post(
            "/sms/bulk",
            {
                "templateId": template.public_id,
                "recipients": [
                    {"recipientId": str(with_phone.pk)},
                    {"recipientId": str(no_phone.pk)},
                ],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        data = response.data["data"]
        self.assertEqual(data["sent"], 1)
        self.assertEqual(len(data["failed"]), 1)
        self.assertEqual(data["failed"][0]["recipientId"], str(no_phone.pk))
        self.assertEqual(SmsMessage.objects.count(), 1)
        balance.refresh_from_db()
        self.assertEqual(balance.used, 1)

    def test_send_works_without_a_balance_row(self):
        student = self.make_student("Asha", 1)
        template = self.make_template("Hello {{studentName}}")
        SmsBalance.objects.all().delete()

        response = self.client.post(
            "/sms/bulk",
            {
                "templateId": template.public_id,
                "recipients": [{"recipientId": str(student.pk)}],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        data = response.data["data"]
        self.assertEqual(data["sent"], 1)
        self.assertEqual(
            data["balance"], {"total": 0, "used": 0, "remaining": 0}
        )
        self.assertEqual(SmsMessage.objects.count(), 1)

    def test_send_does_not_query_records_once_per_recipient(self):
        students = [self.make_student(f"Student {i}", i) for i in range(1, 6)]
        for student in students:
            StudentAttendance.objects.create(
                student=student,
                unit=self.unit,
                date=date(2026, 12, 1),
                status=StudentAttendance.Status.ABSENT,
            )
            Payment.objects.create(
                student=student,
                fee_type="Monthly Fee",
                amount=100,
                paid=100,
                due=0,
                status=Payment.Status.PAID,
                payment_date=date(2026, 12, 2),
                receipt_number=f"R-{student.pk}",
            )
        template = self.make_template(
            "{{studentName}} {{absentDate}} {{feeName}} {{paidAmount}}"
        )
        SmsBalance.objects.create(total=20, used=0)

        with CaptureQueriesContext(connection) as ctx:
            response = self.client.post(
                "/sms/bulk",
                {
                    "templateId": template.public_id,
                    "recipients": [
                        {"recipientId": str(student.pk)} for student in students
                    ],
                },
                format="json",
            )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["data"]["sent"], 5)
        queries = [q["sql"] for q in ctx.captured_queries]
        # One query total for all students (with correlated subqueries), not
        # one SELECT per recipient/attendance/payment source.
        student_queries = [
            sql for sql in queries if 'FROM "students_student"' in sql
        ]
        self.assertEqual(len(student_queries), 1)
        self.assertEqual(
            sum("attendance_studentattendance" in sql for sql in queries), 1
        )
        self.assertEqual(sum("finance_payment" in sql for sql in queries), 1)
