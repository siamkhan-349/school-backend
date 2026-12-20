"""Tests for the payments list, and for the filter it answers with.

`GET /payments?studentId=` is the request the record-payment form makes the
moment a name is picked: it is the payment history shown under that name, next
to the balance the form is about to add to. Answering without the filter would
put another person's receipts on screen while the box still holds whoever is
being paid — the mistake that ends with the wrong number on a receipt.
"""

from datetime import date

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import User
from academics.models import Section, Unit
from core.models import Module, Subscription
from finance.models import Payment
from students.models import Student


class PaymentListTests(TestCase):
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

        unit = Unit.objects.create(label="Class 9", public_id="cls_9")
        section = Section.objects.create(label="Section 1", unit=unit)
        self.asha = Student.objects.create(name="Asha", unit=unit, section=section, roll=1)
        self.rahim = Student.objects.create(name="Rahim", unit=unit, section=section, roll=2)
        self.pay(self.asha, "RCP-1", 1500)
        self.pay(self.rahim, "RCP-2", 2500)

    def pay(self, student, receipt, paid):
        return Payment.objects.create(
            student=student,
            fee_type=Payment.FeeType.MONTHLY,
            amount=paid,
            paid=paid,
            status=Payment.Status.PAID,
            payment_date=date(2026, 9, 1),
            receipt_number=receipt,
        )

    def test_a_student_is_given_their_own_payments_and_nobody_elses(self):
        response = self.client.get("/payments", {"studentId": str(self.asha.pk)})

        self.assertEqual(response.status_code, 200, response.data)
        receipts = [row["receiptNumber"] for row in response.data["data"]["items"]]
        self.assertEqual(receipts, ["RCP-1"])

    def test_a_search_of_the_whole_ledger_still_happens_without_the_filter(self):
        response = self.client.get("/payments")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(len(response.data["data"]["items"]), 2)

    def test_a_student_who_has_paid_nothing_is_given_an_empty_history(self):
        third = Student.objects.create(
            name="Chhobi", unit=self.asha.unit, section=self.asha.section, roll=3
        )

        response = self.client.get("/payments", {"studentId": str(third.pk)})

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["data"]["items"], [])

    def test_an_id_that_names_nobody_is_not_read_as_a_wildcard(self):
        response = self.client.get("/payments", {"studentId": "999999"})

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["data"]["items"], [])

    def test_a_non_numeric_id_is_an_empty_answer_rather_than_a_crash(self):
        response = self.client.get("/payments", {"studentId": "stu_abc"})

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["data"]["items"], [])

    def test_receipt_breakdown_keeps_cycle_and_catalog_link(self):
        """The collect page matches receipts to dues by (name, dueFor); the
        API must not strip the cycle off each breakdown line."""
        Payment.objects.create(
            student=self.asha,
            fee_type="Monthly Fee",
            amount=1000,
            paid=1000,
            status=Payment.Status.PAID,
            payment_date=date(2026, 10, 5),
            receipt_number="RCP-3",
            breakdown=[
                {
                    "feeType": "Monthly Fee",
                    "dueFor": "2026-10-01",
                    "feeItemId": "fee_abc",
                    "amount": 1000,
                    "paid": 1000,
                }
            ],
        )
        response = self.client.get("/payments", {"studentId": str(self.asha.pk)})

        self.assertEqual(response.status_code, 200, response.data)
        row = next(r for r in response.data["data"]["items"] if r["receiptNumber"] == "RCP-3")
        self.assertEqual(
            row["breakdown"],
            [
                {
                    "feeType": "Monthly Fee",
                    "dueFor": "2026-10-01",
                    "feeItemId": "fee_abc",
                    "amount": 1000.0,
                    "paid": 1000.0,
                }
            ],
        )


class DuesMonthFilterTests(TestCase):
    """``/payments/dues?month=`` must ask "who still owes THIS cycle?".

    A charge row alone is not enough: a student may have paid October and
    still owe an old admission fee, and must not show up under October.
    """

    pay = PaymentListTests.pay

    def setUp(self):
        PaymentListTests.setUp(self)
        from students.models import StudentFee
        self.paid_october = Student.objects.create(
            name="Mina", unit=self.asha.unit, section=self.asha.section, roll=11
        )
        self.owes_october = Student.objects.create(
            name="Rita", unit=self.asha.unit, section=self.asha.section, roll=12
        )
        for student, months in (
            (self.paid_october, (date(2026, 10, 1), date(2026, 11, 1))),
            (self.owes_october, (date(2026, 10, 1),)),
        ):
            for due_for in months:
                StudentFee.objects.create(
                    student=student,
                    fee_type="Monthly Fee",
                    fee_name="Monthly Fee",
                    amount=1000,
                    due_for=due_for,
                    source=StudentFee.Source.CYCLE,
                )
            student.total_amount = 2000
            student.due_amount = 1000
            student.save(update_fields=["total_amount", "due_amount"])

        Payment.objects.create(
            student=self.paid_october,
            fee_type="Monthly Fee",
            amount=1000,
            paid=1000,
            status=Payment.Status.PAID,
            payment_date=date(2026, 10, 5),
            receipt_number="RCP-M1",
            breakdown=[
                {
                    "feeName": "Monthly Fee",
                    "dueFor": "2026-10-01",
                    "amount": 1000,
                    "paid": 1000,
                }
            ],
        )

    def test_october_lists_only_the_student_who_has_not_paid_it(self):
        response = self.client.get("/payments/dues", {"month": "2026-10"})

        self.assertEqual(response.status_code, 200, response.data)
        rows = response.data["data"]
        self.assertEqual([row["name"] for row in rows], ["Rita"])
        self.assertEqual(rows[0]["monthDue"], 1000)

    def test_november_lists_the_student_who_paid_october_but_owes_november(self):
        response = self.client.get("/payments/dues", {"month": "2026-11"})

        self.assertEqual(response.status_code, 200, response.data)
        rows = response.data["data"]
        self.assertEqual([row["name"] for row in rows], ["Mina"])
        self.assertEqual(rows[0]["monthDue"], 1000)

    def test_without_a_month_both_balances_are_returned(self):
        response = self.client.get("/payments/dues")

        self.assertEqual(response.status_code, 200, response.data)
        names = sorted(row["name"] for row in response.data["data"])
        self.assertEqual(names, ["Mina", "Rita"])

    def test_multiple_months_return_the_combined_unpaid_total(self):
        response = self.client.get(
            "/payments/dues", {"months": "2026-10,2026-11"}
        )

        self.assertEqual(response.status_code, 200, response.data)
        rows = {row["name"]: row for row in response.data["data"]}
        self.assertEqual(sorted(rows), ["Mina", "Rita"])
        # Rita owes October only; Mina paid October and owes November.
        self.assertEqual(rows["Rita"]["monthDue"], 1000)
        self.assertEqual(rows["Mina"]["monthDue"], 1000)

    def test_a_paid_cycle_inside_a_multi_month_selection_stays_paid(self):
        response = self.client.get(
            "/payments/dues", {"months": "2026-10,2026-11,2026-12"}
        )

        self.assertEqual(response.status_code, 200, response.data)
        rows = {row["name"]: row for row in response.data["data"]}
        self.assertEqual(rows["Mina"]["monthDue"], 1000)
        self.assertEqual(rows["Rita"]["monthDue"], 1000)

    def test_an_invalid_month_inside_the_list_is_a_clear_error(self):
        response = self.client.get("/payments/dues", {"months": "2026-10,Nope"})

        self.assertEqual(response.status_code, 400, response.data)

    def test_an_invalid_month_is_a_clear_error(self):
        response = self.client.get("/payments/dues", {"month": "October"})

        self.assertEqual(response.status_code, 400, response.data)
