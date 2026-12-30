"""Attendance-linked student late fee tests: rules, entries, monthly bill, API."""

from datetime import date, time
from decimal import Decimal

from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from academics.models import Section, Unit
from attendance.models import StudentAttendance
from core.models import Module, Subscription, SystemConfig
from finance.late_fees import (
    clear_late_fee_override,
    resolve_late_fee_rule,
    save_late_fee_rule,
    void_late_for_date,
)
from finance.models import LateFeeEntry, LateFeeRule, Payment
from finance.waivers import waive_fee_row
from students.models import Student, StudentFee


class LateFeeTestBase(TestCase):
    def setUp(self):
        cache.clear()
        Subscription.objects.all().delete()
        Module.objects.all().delete()
        for key, category in (
            ("core", Module.Category.ACADEMIC),
            ("attendance", Module.Category.ADMIN),
            ("payment", Module.Category.FINANCE),
            ("settings", Module.Category.ADMIN),
        ):
            Module.objects.create(
                key=key, name=key.title(), category=category, status=Module.Status.ACTIVE
            )
        Subscription.objects.create(
            status=Subscription.Status.ACTIVE,
            enabled_modules=["core", "attendance", "payment", "settings"],
        )
        self.config = SystemConfig.objects.create(
            platform_name="Test School",
            school_start_time="09:00",
            school_end_time="14:00",
            late_minutes=0,
            weekly_holidays=[],
            holiday_dates=[],
        )
        self.client = APIClient()
        self.admin = User.objects.create_user(
            "boss", "pw", name="Boss", role=User.Role.ADMIN
        )
        self.client.force_authenticate(self.admin)
        self.unit = Unit.objects.create(
            label="Class 9", public_id="cls_9", start_time=time(9, 0), end_time=time(14, 0)
        )
        self.section_a = Section.objects.create(label="A", unit=self.unit)
        self.section_b = Section.objects.create(label="B", unit=self.unit)

    def student(self, name="Nadia", section=None, card_id=""):
        return Student.objects.create(
            name=name,
            unit=self.unit,
            section=section or self.section_a,
            roll=name.lower(),
            admission_date=date(2026, 12, 1),
            card_id=card_id,
        )

    def global_rule(self, **overrides):
        data = {
            "isEnabled": True,
            "amountPerLate": 10,
            "freeLateDays": 0,
            "monthlyCap": 0,
            "effectiveFrom": "2026-12-01",
        }
        data.update(overrides)
        return save_late_fee_rule(data, user=self.admin)

    def bulk(self, student, status, day="2026-12-10", section=None):
        payload = {
            "date": day,
            "unitId": self.unit.public_id,
            "marks": [{"studentId": str(student.pk), "status": status}],
        }
        if section is not None:
            payload["batchId"] = section.public_id
        return self.client.post("/attendance/bulk", payload, format="json")

    def mark_late(self, student, day="2026-12-10"):
        record, _ = StudentAttendance.objects.get_or_create(
            student=student,
            unit=self.unit,
            date=date.fromisoformat(day),
            defaults={"status": StudentAttendance.Status.LATE, "section": student.section},
        )
        record.status = StudentAttendance.Status.LATE
        record.save()
        from finance.late_fees import sync_late_fees_after_attendance

        sync_late_fees_after_attendance([record])
        return record

    def month_row(self, student, month_day=date(2026, 12, 1)):
        return StudentFee.objects.filter(
            student=student,
            source=StudentFee.Source.LATE_FEE,
            due_for=month_day,
        ).first()


class LateFeeRuleTests(LateFeeTestBase):
    def test_precedence_section_then_class_then_global(self):
        self.global_rule(amountPerLate=10)
        self.assertEqual(resolve_late_fee_rule(self.unit, self.section_a)[1], "global")

        save_late_fee_rule(
            {"isEnabled": True, "amountPerLate": 20, "effectiveFrom": "2026-12-01"},
            unit=self.unit,
            user=self.admin,
        )
        rule, scope = resolve_late_fee_rule(self.unit, self.section_a)
        self.assertEqual(scope, "class")
        self.assertEqual(rule.amount_per_late, Decimal("20.00"))

        save_late_fee_rule(
            {"isEnabled": True, "amountPerLate": 30, "effectiveFrom": "2026-12-01"},
            section=self.section_a,
            user=self.admin,
        )
        rule, scope = resolve_late_fee_rule(self.unit, self.section_a)
        self.assertEqual(scope, "section")
        self.assertEqual(rule.amount_per_late, Decimal("30.00"))
        # Section B still sees the class rule.
        rule_b, scope_b = resolve_late_fee_rule(self.unit, self.section_b)
        self.assertEqual(scope_b, "class")
        self.assertEqual(rule_b.amount_per_late, Decimal("20.00"))

    def test_own_rule_off_disables_even_when_global_on(self):
        self.global_rule(amountPerLate=10)
        save_late_fee_rule(
            {"isEnabled": False, "amountPerLate": 0, "effectiveFrom": "2026-12-01"},
            section=self.section_a,
            user=self.admin,
        )
        rule, scope = resolve_late_fee_rule(self.unit, self.section_a)
        self.assertEqual(scope, "section")
        self.assertFalse(rule.is_enabled)

        student = self.student(section=self.section_a)
        self.bulk(student, "late", "2026-12-10", section=self.section_a)
        self.assertEqual(LateFeeEntry.objects.filter(student=student).count(), 0)
        self.assertIsNone(self.month_row(student))

        # Section B (no override) still gets the global rule.
        other = self.student("Rahim", section=self.section_b)
        self.bulk(other, "late", "2026-12-10", section=self.section_b)
        self.assertEqual(LateFeeEntry.objects.filter(student=other).count(), 1)

    def test_clearing_override_returns_to_inherit(self):
        self.global_rule(amountPerLate=10)
        save_late_fee_rule(
            {"isEnabled": True, "amountPerLate": 50, "effectiveFrom": "2026-12-01"},
            section=self.section_a,
            user=self.admin,
        )
        self.assertTrue(LateFeeRule.objects.filter(section=self.section_a).exists())
        clear_late_fee_override(section=self.section_a)
        self.assertFalse(LateFeeRule.objects.filter(section=self.section_a).exists())
        rule, scope = resolve_late_fee_rule(self.unit, self.section_a)
        self.assertEqual(scope, "global")
        self.assertEqual(rule.amount_per_late, Decimal("10.00"))

    def test_validation_requires_amount_when_enabled(self):
        with self.assertRaises(ValueError):
            save_late_fee_rule(
                {"isEnabled": True, "amountPerLate": 0, "effectiveFrom": "2026-12-01"},
                user=self.admin,
            )
        with self.assertRaises(ValueError):
            save_late_fee_rule(
                {"isEnabled": True, "amountPerLate": 10, "effectiveFrom": "bad-date"},
                user=self.admin,
            )


class LateFeeBillingTests(LateFeeTestBase):
    def test_bulk_late_creates_entry_and_consolidated_monthly_row(self):
        self.global_rule(amountPerLate=10)
        student = self.student()
        response = self.bulk(student, "late", "2026-12-10")
        self.assertIn(response.status_code, (200, 201), response.data)
        entry = LateFeeEntry.objects.get(student=student, date=date(2026, 12, 10))
        self.assertEqual(entry.status, LateFeeEntry.Status.ACTIVE)
        self.assertEqual(entry.per_late_amount, Decimal("10.00"))
        self.assertEqual(entry.billed_amount, Decimal("10.00"))

        row = self.month_row(student)
        self.assertIsNotNone(row)
        self.assertEqual(row.fee_name, "Late Fee")
        self.assertEqual(row.amount, Decimal("10.00"))
        self.assertEqual(row.source, StudentFee.Source.LATE_FEE)
        student.refresh_from_db()
        self.assertEqual(student.total_amount, Decimal("10.00"))
        self.assertEqual(student.due_amount, Decimal("10.00"))

        # Second late day the same month updates the SAME row.
        self.bulk(student, "late", "2026-12-11", section=student.section)
        row.refresh_from_db()
        self.assertEqual(row.amount, Decimal("20.00"))
        self.assertEqual(
            StudentFee.objects.filter(
                student=student, source=StudentFee.Source.LATE_FEE
            ).count(),
            1,
        )
        student.refresh_from_db()
        self.assertEqual(student.total_amount, Decimal("20.00"))
        self.assertEqual(student.due_amount, Decimal("20.00"))

    def test_free_days_and_monthly_cap(self):
        self.global_rule(amountPerLate=10, freeLateDays=2, monthlyCap=25)
        student = self.student()
        for day in ("2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05"):
            self.bulk(student, "late", day, section=student.section)
        entries = list(
            LateFeeEntry.objects.filter(student=student, status=LateFeeEntry.Status.ACTIVE)
            .order_by("date")
        )
        self.assertEqual([e.billed_amount for e in entries[:2]], [0, 0])
        self.assertEqual(sum(e.billed_amount for e in entries), Decimal("25.00"))
        self.assertEqual(self.month_row(student).amount, Decimal("25.00"))
        student.refresh_from_db()
        self.assertEqual(student.due_amount, Decimal("25.00"))

    def test_effective_date_blocks_retroactive_charge(self):
        self.global_rule(amountPerLate=10, effectiveFrom="2026-12-10")
        student = self.student()
        self.bulk(student, "late", "2026-12-09", section=student.section)
        self.assertFalse(LateFeeEntry.objects.filter(student=student).exists())
        self.assertIsNone(self.month_row(student))
        self.bulk(student, "late", "2026-12-10", section=student.section)
        self.assertTrue(
            LateFeeEntry.objects.filter(
                student=student, date=date(2026, 12, 10)
            ).exists()
        )

    def test_rate_snapshot_keeps_old_entry_when_rule_changes(self):
        rule = self.global_rule(amountPerLate=10)
        student = self.student()
        self.mark_late(student, "2026-12-10")
        rule.amount_per_late = Decimal("50.00")
        rule.save()
        self.mark_late(student, "2026-12-11")
        entries = list(
            LateFeeEntry.objects.filter(student=student).order_by("date")
        )
        self.assertEqual(entries[0].per_late_amount, Decimal("10.00"))
        self.assertEqual(entries[1].per_late_amount, Decimal("50.00"))
        self.assertEqual(self.month_row(student).amount, Decimal("60.00"))

    def test_attendance_correction_voids_unpaid_entry_and_updates_row(self):
        self.global_rule(amountPerLate=10)
        student = self.student()
        self.mark_late(student, "2026-12-10")
        self.mark_late(student, "2026-12-11")
        self.assertEqual(self.month_row(student).amount, Decimal("20.00"))

        # Correct via the roster API: late -> present.
        response = self.bulk(student, "present", "2026-12-11", section=student.section)
        self.assertEqual(response.status_code, 200, response.data)
        entry = LateFeeEntry.objects.get(student=student, date=date(2026, 12, 11))
        self.assertEqual(entry.status, LateFeeEntry.Status.VOID)
        self.assertEqual(self.month_row(student).amount, Decimal("10.00"))
        student.refresh_from_db()
        self.assertEqual(student.total_amount, Decimal("10.00"))

        # Correct the last late day too: the monthly row disappears.
        self.bulk(student, "leave", "2026-12-10", section=student.section)
        self.assertIsNone(self.month_row(student))
        student.refresh_from_db()
        self.assertEqual(student.total_amount, Decimal("0.00"))
        self.assertEqual(student.due_amount, Decimal("0.00"))

    def test_tap_late_creates_entry(self):
        self.global_rule(amountPerLate=15)
        student = self.student(card_id="CARD-1")
        response = self.client.post(
            "/attendance/tap",
            {"cardId": "CARD-1", "date": "2026-12-10", "at": "09:30"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["data"]["status"], "late")
        entry = LateFeeEntry.objects.get(student=student, date=date(2026, 12, 10))
        self.assertEqual(entry.billed_amount, Decimal("15.00"))

    def test_paid_monthly_row_is_never_auto_changed(self):
        self.global_rule(amountPerLate=10)
        student = self.student()
        self.mark_late(student, "2026-12-10")
        row = self.month_row(student)
        Payment.objects.create(
            student=student,
            fee_type="Late Fee",
            amount=10,
            paid=10,
            status=Payment.Status.PAID,
            payment_date=date(2026, 12, 12),
            receipt_number="R-LATE-1",
            breakdown=[
                {
                    "feeType": "Late Fee",
                    "feeName": "Late Fee",
                    "amount": 10,
                    "paid": 10,
                    "dueFor": "2026-12-01",
                    "lateDays": 1,
                }
            ],
        )
        student.recalculate_fees()
        self.assertEqual(student.due_amount, Decimal("0.00"))

        # Attendance correction must not void the entry or change the row.
        voided = void_late_for_date(student.pk, date(2026, 12, 10))
        self.assertFalse(voided)
        entry = LateFeeEntry.objects.get(student=student, date=date(2026, 12, 10))
        self.assertEqual(entry.status, LateFeeEntry.Status.ACTIVE)
        row.refresh_from_db()
        self.assertEqual(row.amount, Decimal("10.00"))
        student.refresh_from_db()
        self.assertEqual(student.total_amount, Decimal("10.00"))

        # A new late day in the same paid month leaves the frozen row as is.
        self.mark_late(student, "2026-12-15")
        row.refresh_from_db()
        self.assertEqual(row.amount, Decimal("10.00"))

    def test_waived_monthly_row_is_never_auto_changed(self):
        self.global_rule(amountPerLate=10)
        student = self.student()
        self.mark_late(student, "2026-12-10")
        row = self.month_row(student)
        waive_fee_row(student.pk, row.pk, reason="Goodwill", user=self.admin)
        student.refresh_from_db()
        row.refresh_from_db()
        self.assertEqual(row.waived_amount, Decimal("10.00"))
        voided = void_late_for_date(student.pk, date(2026, 12, 10))
        self.assertFalse(voided)
        self.assertEqual(
            LateFeeEntry.objects.get(student=student, date=date(2026, 12, 10)).status,
            LateFeeEntry.Status.ACTIVE,
        )
        row.refresh_from_db()
        self.assertEqual(row.waived_amount, Decimal("10.00"))
        self.assertEqual(row.amount, Decimal("10.00"))

    def test_delete_attendance_voids_unpaid_late_entry(self):
        self.global_rule(amountPerLate=10)
        student = self.student()
        record = self.mark_late(student, "2026-12-10")
        response = self.client.delete(f"/attendance/{record.public_id}")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(
            LateFeeEntry.objects.get(student=student, date=date(2026, 12, 10)).status,
            LateFeeEntry.Status.VOID,
        )
        self.assertIsNone(self.month_row(student))


class LateFeeApiTests(LateFeeTestBase):
    def test_admin_can_save_global_rule_via_settings(self):
        payload = {
            "lateFeeEnabled": True,
            "lateFeeAmount": 12.5,
            "lateFeeFreeDays": 1,
            "lateFeeMonthlyCap": 100,
            "lateFeeEffectiveFrom": "2026-12-01",
        }
        response = self.client.put("/system/config", payload, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        data = response.data["data"]
        self.assertTrue(data["lateFeeEnabled"])
        self.assertEqual(data["lateFeeAmount"], 12.5)
        self.assertEqual(data["lateFeeFreeDays"], 1)
        self.assertEqual(data["lateFeeMonthlyCap"], 100)
        self.assertEqual(data["lateFeeEffectiveFrom"], "2026-12-01")

        # GET returns the same rule.
        response = self.client.get("/system/config")
        self.assertEqual(response.data["data"]["lateFeeAmount"], 12.5)

        # Non-admin (accountant) is refused by the existing permission split.
        accountant = User.objects.create_user(
            "acc", "pw", name="Acc", role=User.Role.ACCOUNTANT
        )
        self.client.force_authenticate(accountant)
        response = self.client.put(
            "/system/config", {"lateFeeEnabled": False}, format="json"
        )
        self.assertEqual(response.status_code, 403)

    def test_global_rule_validation_error(self):
        response = self.client.put(
            "/system/config",
            {"lateFeeEnabled": True, "lateFeeAmount": 0},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data["success"])

    def test_class_and_section_override_via_meta_api(self):
        response = self.client.put(
            f"/meta/classes/{self.unit.public_id}",
            {
                "lateFeeRule": {
                    "isEnabled": True,
                    "amountPerLate": 20,
                    "freeLateDays": 0,
                    "monthlyCap": 0,
                    "effectiveFrom": "2026-12-01",
                }
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        rule = response.data["data"]["lateFeeRule"]
        self.assertEqual(rule["scope"], "class")
        self.assertEqual(rule["amountPerLate"], 20)

        response = self.client.put(
            f"/meta/sections/{self.section_a.public_id}",
            {
                "lateFeeRule": {
                    "isEnabled": False,
                    "amountPerLate": 0,
                    "effectiveFrom": "2026-12-01",
                }
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(response.data["data"]["lateFeeRule"]["isEnabled"])

        sections = self.client.get(
            "/meta/sections", {"unitId": self.unit.public_id}
        )
        self.assertEqual(sections.status_code, 200)
        by_id = {s["id"]: s for s in sections.data["data"]}
        self.assertFalse(by_id[self.section_a.public_id]["lateFeeRule"]["isEnabled"])
        self.assertIsNone(by_id[self.section_b.public_id]["lateFeeRule"])

        # Clear override -> null, inherits again.
        response = self.client.put(
            f"/meta/sections/{self.section_a.public_id}",
            {"lateFeeRule": None},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIsNone(response.data["data"]["lateFeeRule"])

        # Invalid rule rolls the whole update back.
        response = self.client.put(
            f"/meta/classes/{self.unit.public_id}",
            {
                "label": "Changed Label",
                "lateFeeRule": {"isEnabled": True, "amountPerLate": 0},
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.unit.refresh_from_db()
        self.assertEqual(self.unit.label, "Class 9")

    def test_student_fee_dues_and_late_days_endpoint(self):
        self.global_rule(amountPerLate=10)
        student = self.student()
        self.bulk(student, "late", "2026-12-10", section=student.section)
        self.bulk(student, "late", "2026-12-11", section=student.section)
        row = self.month_row(student)

        response = self.client.get(f"/students/{student.pk}")
        self.assertEqual(response.status_code, 200, response.data)
        dues = response.data["data"]["feeDues"]
        late_due = next(d for d in dues if d["source"] == "late_fee")
        self.assertEqual(late_due["name"], "Late Fee")
        self.assertEqual(late_due["amount"], 20.0)
        self.assertEqual(late_due["lateDays"], 2)

        response = self.client.get(
            "/fees/late-days",
            {"studentId": str(student.pk), "feeRowId": str(row.pk)},
        )
        self.assertEqual(response.status_code, 200, response.data)
        data = response.data["data"]
        self.assertEqual(data["month"], "2026-12")
        self.assertEqual(data["lateDays"], 2)
        self.assertEqual(len(data["days"]), 2)
        self.assertEqual(data["days"][0]["date"], "2026-12-10")
        self.assertEqual(data["billedTotal"], 20.0)

    def test_breakdown_keeps_late_days_for_receipt(self):
        self.global_rule(amountPerLate=10)
        student = self.student()
        self.mark_late(student, "2026-12-10")
        row = self.month_row(student)
        response = self.client.post(
            "/payments",
            {
                "studentId": str(student.pk),
                "breakdown": [
                    {
                        "feeName": "Late Fee",
                        "amount": 10,
                        "paid": 10,
                        "dueFor": "2026-12-01",
                        "lateDays": 1,
                    }
                ],
                "paymentDate": "2026-12-12",
                "paymentMethod": "cash",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        payment = Payment.objects.get(student=student)
        self.assertEqual(payment.breakdown[0]["lateDays"], 1)
        self.assertEqual(response.data["data"]["breakdown"][0]["lateDays"], 1)
        row.refresh_from_db()
        student.refresh_from_db()
        self.assertEqual(student.due_amount, Decimal("0.00"))

    def test_student_list_late_days_are_grouped_without_n_plus_one(self):
        self.global_rule(amountPerLate=10)
        first = self.student("Asha")
        second = self.student("Babul")
        third = self.student("Chitra")
        self.bulk(first, "late", "2026-12-10", section=first.section)
        self.bulk(first, "late", "2026-12-11", section=first.section)
        self.mark_late(first, "2027-01-05")
        second_response = self.bulk(second, "late", "2026-12-10", section=second.section)
        self.assertIn(second_response.status_code, (200, 201), second_response.data)

        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get("/students", {"perPage": 100})

        self.assertEqual(response.status_code, 200, response.data)
        rows = {row["id"]: row for row in response.data["data"]["items"]}
        self.assertIn(str(first.pk), rows)
        self.assertIn(str(second.pk), rows)
        self.assertIn(str(third.pk), rows)

        def late_days(student):
            return {
                row["dueFor"]: row["lateDays"]
                for row in rows[str(student.pk)]["feeDues"]
                if row["source"] == "late_fee"
            }

        self.assertEqual(
            late_days(first), {"2026-12-01": 2, "2027-01-01": 1}
        )
        self.assertEqual(late_days(second), {"2026-12-01": 1})
        self.assertEqual(late_days(third), {})
        late_queries = [
            q["sql"]
            for q in ctx.captured_queries
            if "finance_latefeeentry" in q["sql"].lower()
        ]
        self.assertEqual(len(late_queries), 1)
