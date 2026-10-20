"""Section-aware fee catalog tests.

Fees are defined per class, optionally per department and/or section. A
section row overrides the same fee name at class/department level for the
students in that section, while unrelated fees still come from the
broader scope. These tests pin that precedence and the API contract.
"""

from datetime import date
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import User
from academics.models import Department, Section, Unit
from core.models import Module, Subscription
from finance.cycle import catalog_for_student, generate_cycle_dues
from finance.models import FeeItem
from students.models import Student, StudentFee


class FeeCatalogSectionTests(TestCase):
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

        self.unit = Unit.objects.create(label="Class 6", public_id="cls_6")
        self.department = Department.objects.create(label="Science", unit=self.unit)
        self.section_a = Section.objects.create(label="A", unit=self.unit)
        self.section_b = Section.objects.create(label="B", unit=self.unit)
        self.other_unit = Unit.objects.create(label="Class 7", public_id="cls_7")
        self.other_section = Section.objects.create(label="A", unit=self.other_unit)

        self.common = FeeItem.objects.create(
            unit=self.unit, name="Monthly Fee", amount=500, cycle_days=30
        )
        self.department_fee = FeeItem.objects.create(
            unit=self.unit,
            department=self.department,
            name="Lab Fee",
            amount=300,
        )
        self.section_fee = FeeItem.objects.create(
            unit=self.unit,
            section=self.section_a,
            name="Monthly Fee",
            amount=600,
            cycle_days=30,
        )

    def test_section_overrides_the_same_name_but_keeps_other_fees(self):
        items = {
            item.name: item.amount
            for item in catalog_for_student(
                self.unit, self.department, self.section_a
            )
        }

        self.assertEqual(items["Monthly Fee"], Decimal("600"))
        self.assertEqual(items["Lab Fee"], Decimal("300"))

    def test_a_different_section_keeps_the_class_amount(self):
        items = {
            item.name: item.amount
            for item in catalog_for_student(
                self.unit, self.department, self.section_b
            )
        }

        self.assertEqual(items["Monthly Fee"], Decimal("500"))
        self.assertEqual(items["Lab Fee"], Decimal("300"))

    def test_section_wins_over_department_for_the_same_name(self):
        FeeItem.objects.create(
            unit=self.unit,
            department=self.department,
            name="Monthly Fee",
            amount=550,
            cycle_days=30,
        )

        items = {
            item.name: item.amount
            for item in catalog_for_student(
                self.unit, self.department, self.section_a
            )
        }

        self.assertEqual(items["Monthly Fee"], Decimal("600"))

    def test_department_and_section_row_is_most_specific(self):
        FeeItem.objects.create(
            unit=self.unit,
            department=self.department,
            section=self.section_a,
            name="Monthly Fee",
            amount=700,
            cycle_days=30,
        )

        items = {
            item.name: item.amount
            for item in catalog_for_student(
                self.unit, self.department, self.section_a
            )
        }

        self.assertEqual(items["Monthly Fee"], Decimal("700"))

    def test_merged_api_returns_section_scope_and_overrides_by_name(self):
        response = self.client.get(
            "/fees/catalog",
            {
                "classId": self.unit.public_id,
                "departmentId": self.department.public_id,
                "sectionId": self.section_a.public_id,
                "merged": "true",
            },
        )

        self.assertEqual(response.status_code, 200, response.data)
        rows = {row["name"]: row for row in response.data["data"]}
        self.assertEqual(rows["Monthly Fee"]["amount"], 600)
        self.assertEqual(rows["Monthly Fee"]["sectionId"], self.section_a.public_id)
        self.assertEqual(rows["Monthly Fee"]["section"], "A")
        self.assertEqual(rows["Lab Fee"]["amount"], 300)

    def test_put_creates_a_row_in_the_section_scope(self):
        response = self.client.put(
            "/fees/catalog",
            {
                "classId": self.unit.public_id,
                "departmentId": self.department.public_id,
                "sectionId": self.section_a.public_id,
                "fees": [{"name": "Monthly Fee", "amount": 650, "cycleDays": 30}],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        row = FeeItem.objects.get(
            unit=self.unit,
            department=self.department,
            section=self.section_a,
            name="Monthly Fee",
        )
        self.assertEqual(row.amount, Decimal("650"))

    def test_put_rejects_invalid_rows_without_a_partial_save(self):
        before = FeeItem.objects.count()
        response = self.client.put(
            "/fees/catalog",
            {
                "classId": self.unit.public_id,
                "fees": [
                    {"name": "Valid New Fee", "amount": 100, "cycleDays": 0},
                    {"name": "Bad Fee", "amount": -50, "cycleDays": 0},
                ],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(FeeItem.objects.count(), before)
        self.assertFalse(FeeItem.objects.filter(name="Valid New Fee").exists())
        self.assertIn(
            "amount must be a number 0 or greater", response.data["message"]
        )
        self.assertEqual(len(response.data["errors"]["fees"]), 1)

    def test_put_returns_every_invalid_row_error(self):
        response = self.client.put(
            "/fees/catalog",
            {
                "classId": self.unit.public_id,
                "fees": [
                    {"name": "Negative Fee", "amount": -1, "cycleDays": 0},
                    {"name": "Fractional Cycle", "amount": 100, "cycleDays": 30.5},
                ],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400, response.data)
        errors = response.data["errors"]["fees"]
        self.assertEqual(len(errors), 2)
        self.assertTrue(any("Negative Fee" in error for error in errors))
        self.assertTrue(any("Fractional Cycle" in error for error in errors))
        self.assertIn("cycle must be a whole number", errors[1])

    def test_put_rejects_duplicate_names_in_one_request(self):
        response = self.client.put(
            "/fees/catalog",
            {
                "classId": self.unit.public_id,
                "fees": [
                    {"name": "Duplicate Fee", "amount": 100, "cycleDays": 0},
                    {"name": "duplicate fee", "amount": 200, "cycleDays": 0},
                ],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("appears more than once", response.data["message"])
        self.assertFalse(FeeItem.objects.filter(name__iexact="Duplicate Fee").exists())

    def test_section_from_another_class_is_rejected(self):
        response = self.client.get(
            "/fees/catalog",
            {
                "classId": self.unit.public_id,
                "sectionId": self.other_section.public_id,
            },
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("Section does not belong", response.data["message"])

    def test_overview_exposes_the_section_fields(self):
        response = self.client.get("/fees/catalog/overview")

        self.assertEqual(response.status_code, 200, response.data)
        row = next(
            r for r in response.data["data"] if r["name"] == "Monthly Fee"
            and r["sectionId"] == self.section_a.public_id
        )
        self.assertEqual(row["section"], "A")

    def test_cycle_dues_use_the_section_override(self):
        student = Student.objects.create(
            name="Asha",
            unit=self.unit,
            department=self.department,
            section=self.section_a,
            roll=1,
            admission_date=date(2026, 1, 1),
            status=Student.Status.ACTIVE,
        )

        result = generate_cycle_dues(as_of=date(2026, 1, 1))

        self.assertEqual(result["created"], 1)
        due = StudentFee.objects.get(student=student)
        self.assertEqual(due.amount, Decimal("600"))
        self.assertEqual(due.fee_item_id, self.section_fee.id)
