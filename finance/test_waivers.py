"""Fee waiver API tests: single-row waive and class/section month waive."""

from datetime import date

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import User
from academics.models import Department, Section, Unit
from core.models import Module, Subscription
from finance.cycle import generate_cycle_dues
from finance.frontend_views import months_outstanding
from finance.models import FeeItem, Payment
from students.models import Student, StudentFee


class WaiverApiTests(TestCase):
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

        self.unit = Unit.objects.create(
            label="Class 9", public_id="cls_9", has_departments=True
        )
        self.section_a = Section.objects.create(label="A", unit=self.unit)
        self.section_b = Section.objects.create(label="B", unit=self.unit)
        self.department = Department.objects.create(
            label="Science", unit=self.unit
        )
        self.monthly = FeeItem.objects.create(
            unit=self.unit,
            name="Monthly Fee",
            amount=1000,
            cycle_days=30,
        )
        self.tiffin = FeeItem.objects.create(
            unit=self.unit,
            name="Tiffin Fee",
            amount=500,
            cycle_days=30,
        )

    def _student(self, name="Nadia", section=None, status=Student.Status.ACTIVE):
        return Student.objects.create(
            name=name,
            unit=self.unit,
            section=section or self.section_a,
            department=self.department,
            roll=name.lower(),
            admission_date=date(2026, 10, 1),
            status=status,
        )

    def _fee(
        self,
        student,
        name="Monthly Fee",
        amount=1000,
        due_for=date(2026, 10, 1),
        fee_item=None,
    ):
        return StudentFee.objects.create(
            student=student,
            fee_type=name,
            fee_name=name,
            amount=amount,
            due_for=due_for,
            fee_item=fee_item,
            source=StudentFee.Source.CYCLE if fee_item else StudentFee.Source.MANUAL,
        )

    def _set_balance(self, student, total, paid=0):
        student.total_amount = total
        student.paid_amount = paid
        student.due_amount = total - paid
        student.save(update_fields=["total_amount", "paid_amount", "due_amount"])

    def _pay(self, student, name, due_for, paid, status=Payment.Status.PAID):
        payment = Payment.objects.create(
            student=student,
            fee_type=name,
            amount=paid,
            paid=paid,
            status=status,
            payment_date=date(2026, 10, 5),
            receipt_number=f"RCP-{student.pk}-{Payment.objects.count()}",
            breakdown=[
                {
                    "feeType": name,
                    "feeName": name,
                    "dueFor": due_for.isoformat(),
                    "amount": paid,
                    "paid": paid,
                }
            ],
        )
        return payment

    def test_single_full_waive_removes_unpaid_part_and_keeps_audit_row(self):
        student = self._student()
        row = self._fee(student)
        self._set_balance(student, 1000)

        response = self.client.post(
            "/fees/waive",
            {
                "studentId": str(student.pk),
                "feeRowId": row.pk,
                "reason": "Principal approved hardship",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        data = response.data["data"]
        self.assertEqual(data["waivedNow"], 1000.0)
        self.assertEqual(data["waivedAmount"], 1000.0)
        self.assertEqual(data["netAmount"], 0.0)
        self.assertEqual(data["dueAmount"], 0.0)
        self.assertEqual(data["waiverReason"], "Principal approved hardship")
        row.refresh_from_db()
        student.refresh_from_db()
        self.assertTrue(StudentFee.objects.filter(pk=row.pk).exists())
        self.assertEqual(float(row.amount), 1000.0)
        self.assertEqual(float(row.waived_amount), 1000.0)
        self.assertEqual(row.waiver_reason, "Principal approved hardship")
        self.assertEqual(row.waived_by_id, self.admin.pk)
        self.assertIsNotNone(row.waived_at)
        self.assertEqual(float(student.total_amount), 0.0)
        self.assertEqual(float(student.due_amount), 0.0)

        second = self.client.post(
            "/fees/waive",
            {"studentId": str(student.pk), "feeRowId": row.pk},
            format="json",
        )
        self.assertEqual(second.status_code, 400, second.data)
        row.refresh_from_db()
        self.assertEqual(float(row.waived_amount), 1000.0)

    def test_partial_waive_after_payment_never_touches_paid_portion(self):
        student = self._student()
        row = self._fee(student)
        self._pay(student, "Monthly Fee", date(2026, 10, 1), 400, Payment.Status.PARTIAL)
        self._set_balance(student, 1000, 400)

        too_much = self.client.post(
            "/fees/waive",
            {"studentId": str(student.pk), "feeRowId": row.pk, "amount": 601},
            format="json",
        )
        self.assertEqual(too_much.status_code, 400, too_much.data)

        response = self.client.post(
            "/fees/waive",
            {"studentId": str(student.pk), "feeRowId": row.pk, "amount": 250},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        row.refresh_from_db()
        student.refresh_from_db()
        self.assertEqual(float(row.waived_amount), 250.0)
        self.assertEqual(float(row.net_amount), 750.0)
        self.assertEqual(float(student.total_amount), 750.0)
        self.assertEqual(float(student.paid_amount), 400.0)
        self.assertEqual(float(student.due_amount), 350.0)
        self.assertEqual(months_outstanding(student, ["2026-10"]), 350.0)

        # Blank amount waives only the remaining unpaid 350, leaving the paid
        # 400 charge on the row intact.
        rest = self.client.post(
            "/fees/waive",
            {"studentId": str(student.pk), "feeRowId": row.pk},
            format="json",
        )
        self.assertEqual(rest.status_code, 200, rest.data)
        self.assertEqual(rest.data["data"]["waivedNow"], 350.0)
        row.refresh_from_db()
        student.refresh_from_db()
        self.assertEqual(float(row.amount), 1000.0)
        self.assertEqual(float(row.waived_amount), 600.0)
        self.assertEqual(float(row.net_amount), 400.0)
        self.assertEqual(float(student.total_amount), 400.0)
        self.assertEqual(float(student.due_amount), 0.0)
        self.assertEqual(months_outstanding(student, ["2026-10"]), 0.0)

    def test_fully_paid_row_cannot_be_waived(self):
        student = self._student()
        row = self._fee(student)
        self._pay(student, "Monthly Fee", date(2026, 10, 1), 1000)
        self._set_balance(student, 1000, 1000)

        response = self.client.post(
            "/fees/waive",
            {
                "studentId": str(student.pk),
                "feeRowId": row.pk,
                "reason": "should fail",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400, response.data)
        row.refresh_from_db()
        self.assertEqual(float(row.waived_amount), 0.0)
        self.assertEqual(row.waiver_reason, "")

    def test_waive_rejects_wrong_student_and_invalid_amounts(self):
        owner = self._student("Owner")
        other = self._student("Other")
        row = self._fee(owner)
        self._set_balance(owner, 1000)

        wrong = self.client.post(
            "/fees/waive",
            {"studentId": str(other.pk), "feeRowId": row.pk},
            format="json",
        )
        self.assertEqual(wrong.status_code, 404, wrong.data)

        for amount in (0, -5, "abc"):
            bad = self.client.post(
                "/fees/waive",
                {"studentId": str(owner.pk), "feeRowId": row.pk, "amount": amount},
                format="json",
            )
            self.assertEqual(bad.status_code, 400, bad.data)

        missing = self.client.post(
            "/fees/waive", {"studentId": str(owner.pk)}, format="json"
        )
        self.assertEqual(missing.status_code, 400, missing.data)

    def test_waive_endpoint_permissions_and_student_serializer(self):
        student = self._student()
        row = self._fee(student)
        self._set_balance(student, 1000)

        teacher = User.objects.create_user(
            "teach", "pw", name="Teacher", role=User.Role.TEACHER
        )
        self.client.force_authenticate(teacher)
        denied = self.client.post(
            "/fees/waive",
            {"studentId": str(student.pk), "feeRowId": row.pk},
            format="json",
        )
        self.assertEqual(denied.status_code, 403, denied.data)

        accountant = User.objects.create_user(
            "accounts", "pw", name="Accounts", role=User.Role.ACCOUNTANT
        )
        self.client.force_authenticate(accountant)
        allowed = self.client.post(
            "/fees/waive",
            {
                "studentId": str(student.pk),
                "feeRowId": row.pk,
                "amount": 300,
                "reason": "Sibling discount",
            },
            format="json",
        )
        self.assertEqual(allowed.status_code, 200, allowed.data)

        self.client.force_authenticate(self.admin)
        detail = self.client.get(f"/students/{student.pk}")
        self.assertEqual(detail.status_code, 200, detail.data)
        payload = detail.data["data"]
        self.assertEqual(payload["dueAmount"], 700.0)
        self.assertEqual(payload["feeBreakdown"]["Monthly Fee"], 700.0)
        self.assertEqual(len(payload["feeDues"]), 1)
        due = payload["feeDues"][0]
        self.assertEqual(due["id"], row.pk)
        self.assertEqual(due["amount"], 700.0)
        self.assertEqual(due["originalAmount"], 1000.0)
        self.assertEqual(due["waivedAmount"], 300.0)
        self.assertEqual(due["waiverReason"], "Sibling discount")

    def test_waived_month_is_not_regenerated_by_cycle_job(self):
        self.tiffin.delete()
        student = self._student()
        row = self._fee(student, fee_item=self.monthly)
        self._set_balance(student, 1000)

        response = self.client.post(
            "/fees/waive",
            {"studentId": str(student.pk), "feeRowId": row.pk},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)

        result = generate_cycle_dues(
            as_of=date(2026, 10, 1), student_ids=[student.pk]
        )
        self.assertEqual(result["created"], 0)
        self.assertEqual(student.fee_breakdown.count(), 1)
        row.refresh_from_db()
        self.assertEqual(float(row.waived_amount), 1000.0)
        # The next cycle still accrues normally from the waived row's due_for.
        next_cycle = generate_cycle_dues(
            as_of=date(2026, 11, 1), student_ids=[student.pk]
        )
        self.assertEqual(next_cycle["created"], 1)
        self.assertEqual(student.fee_breakdown.count(), 2)
        student.refresh_from_db()
        self.assertEqual(float(student.total_amount), 1000.0)
        self.assertEqual(float(student.due_amount), 1000.0)

    def test_bulk_month_preview_and_apply_only_touches_unpaid_in_scope(self):
        a = self._student("Ayesha", self.section_a)
        self._fee(a, "Monthly Fee", 1000, fee_item=self.monthly)
        self._fee(a, "Tiffin Fee", 500, fee_item=self.tiffin)
        self._set_balance(a, 1500)

        b = self._student("Bithi", self.section_a)
        self._fee(b, "Monthly Fee", 1000, fee_item=self.monthly)
        self._pay(b, "Monthly Fee", date(2026, 10, 1), 1000)
        self._set_balance(b, 1000, 1000)

        c = self._student("Chitra", self.section_b)
        self._fee(c, "Monthly Fee", 1000, fee_item=self.monthly)
        self._set_balance(c, 1000)

        inactive = self._student("Dina", self.section_a, Student.Status.INACTIVE)
        self._fee(inactive, "Monthly Fee", 1000)
        self._set_balance(inactive, 1000)

        scope = {
            "classId": self.unit.public_id,
            "sectionId": self.section_a.public_id,
            "month": "2026-10",
        }
        preview = self.client.get("/fees/bulk-waive", scope)
        self.assertEqual(preview.status_code, 200, preview.data)
        pdata = preview.data["data"]
        self.assertEqual(pdata["students"], 1)
        self.assertEqual(pdata["rows"], 2)
        self.assertEqual(pdata["totalAmount"], 1500.0)
        by_name = {row["name"]: row for row in pdata["fees"]}
        self.assertEqual(by_name["Monthly Fee"]["amount"], 1000.0)
        self.assertEqual(by_name["Tiffin Fee"]["amount"], 500.0)

        # Only the selected fee in the selected section.
        applied = self.client.post(
            "/fees/bulk-waive",
            {**scope, "feeNames": ["Monthly Fee"], "reason": "Flood relief"},
            format="json",
        )
        self.assertEqual(applied.status_code, 200, applied.data)
        self.assertEqual(applied.data["data"]["students"], 1)
        self.assertEqual(applied.data["data"]["rows"], 1)
        self.assertEqual(applied.data["data"]["totalAmount"], 1000.0)

        a.refresh_from_db()
        b.refresh_from_db()
        c.refresh_from_db()
        inactive.refresh_from_db()
        self.assertEqual(float(a.total_amount), 500.0)
        self.assertEqual(float(a.due_amount), 500.0)
        self.assertEqual(float(b.total_amount), 1000.0)
        self.assertEqual(float(b.due_amount), 0.0)
        self.assertEqual(float(c.due_amount), 1000.0)
        self.assertEqual(float(inactive.due_amount), 1000.0)
        monthly_a = a.fee_breakdown.get(fee_name="Monthly Fee")
        tiffin_a = a.fee_breakdown.get(fee_name="Tiffin Fee")
        monthly_b = b.fee_breakdown.get(fee_name="Monthly Fee")
        self.assertEqual(float(monthly_a.waived_amount), 1000.0)
        self.assertEqual(monthly_a.waiver_reason, "Flood relief")
        self.assertEqual(monthly_a.waived_by_id, self.admin.pk)
        self.assertEqual(float(tiffin_a.waived_amount), 0.0)
        # Paid row untouched even though it was in the class/section scope.
        self.assertEqual(float(monthly_b.waived_amount), 0.0)

        # Fee already waived disappears from the next preview; applying the
        # same selection again is a no-op.
        preview2 = self.client.get("/fees/bulk-waive", scope)
        self.assertEqual(preview2.data["data"]["totalAmount"], 500.0)
        again = self.client.post(
            "/fees/bulk-waive",
            {**scope, "feeNames": ["Monthly Fee"]},
            format="json",
        )
        self.assertEqual(again.status_code, 200, again.data)
        self.assertEqual(again.data["data"]["rows"], 0)
        self.assertEqual(again.data["data"]["totalAmount"], 0.0)
        a.refresh_from_db()
        self.assertEqual(float(a.due_amount), 500.0)

        # Omit feeNames = all fees in the month; Tiffin clears, Ayesha is clear.
        rest = self.client.post(
            "/fees/bulk-waive", {**scope, "month": "2026-10"}, format="json"
        )
        self.assertEqual(rest.status_code, 200, rest.data)
        self.assertEqual(rest.data["data"]["rows"], 1)
        self.assertEqual(rest.data["data"]["totalAmount"], 500.0)
        a.refresh_from_db()
        self.assertEqual(float(a.total_amount), 0.0)
        self.assertEqual(float(a.due_amount), 0.0)

        empty = self.client.post(
            "/fees/bulk-waive", {**scope, "feeNames": []}, format="json"
        )
        self.assertEqual(empty.status_code, 400, empty.data)

    def test_bulk_waive_validates_scope_and_permissions(self):
        bad_month = self.client.get(
            "/fees/bulk-waive",
            {
                "classId": self.unit.public_id,
                "sectionId": self.section_a.public_id,
                "month": "2026-13",
            },
        )
        self.assertEqual(bad_month.status_code, 400, bad_month.data)

        wrong_class = self.client.get(
            "/fees/bulk-waive",
            {
                "classId": "cls_missing",
                "month": "2026-10",
            },
        )
        self.assertEqual(wrong_class.status_code, 400, wrong_class.data)

        missing_class = self.client.get("/fees/bulk-waive", {"month": "2026-10"})
        self.assertEqual(missing_class.status_code, 400, missing_class.data)

        teacher = User.objects.create_user(
            "teach2", "pw", name="Teacher", role=User.Role.TEACHER
        )
        self.client.force_authenticate(teacher)
        denied = self.client.post(
            "/fees/bulk-waive",
            {
                "classId": self.unit.public_id,
                "sectionId": self.section_a.public_id,
                "month": "2026-10",
            },
            format="json",
        )
        self.assertEqual(denied.status_code, 403, denied.data)

    def test_bulk_waive_can_filter_by_department(self):
        science = self._student("Science Kid", self.section_a)
        science.department = self.department
        science.save(update_fields=["department"])
        arts = Department.objects.create(label="Arts", unit=self.unit)
        arts_student = self._student("Arts Kid", self.section_a)
        arts_student.department = arts
        arts_student.save(update_fields=["department"])
        self._fee(science, "Monthly Fee", 1000)
        self._fee(arts_student, "Monthly Fee", 1000)
        self._set_balance(science, 1000)
        self._set_balance(arts_student, 1000)

        scope = {
            "classId": self.unit.public_id,
            "sectionId": self.section_a.public_id,
            "departmentId": self.department.public_id,
            "month": "2026-10",
        }
        preview = self.client.get("/fees/bulk-waive", scope)
        self.assertEqual(preview.status_code, 200, preview.data)
        self.assertEqual(preview.data["data"]["students"], 1)
        self.assertEqual(preview.data["data"]["totalAmount"], 1000.0)

        applied = self.client.post("/fees/bulk-waive", scope, format="json")
        self.assertEqual(applied.status_code, 200, applied.data)
        self.assertEqual(applied.data["data"]["rows"], 1)
        science.refresh_from_db()
        arts_student.refresh_from_db()
        self.assertEqual(float(science.due_amount), 0.0)
        self.assertEqual(float(arts_student.due_amount), 1000.0)
