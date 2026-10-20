"""Staff late → hajira cut on the monthly payroll sheet.

The Payroll card owns the rule: N late days = one day's pay, either any days
in the month or consecutive runs. These tests pin the arithmetic so a change
to the settings cannot quietly start (or stop) docking a teacher's salary.
"""

from datetime import date

from django.test import TestCase

from attendance.models import StaffAttendance
from core.models import SystemConfig
from finance.frontend_views import SalaryViewSet
from staff.models import Teacher


class StaffLateCutTests(TestCase):
    def setUp(self):
        self.teacher = Teacher.objects.create(
            name="Rahim",
            basic_salary=30000,
            extra_allowance=0,
            working_days=30,
        )
        self.config = SystemConfig.objects.create(
            platform_name="Test School",
            staff_late_days_per_cut=3,
            staff_late_cut_mode=SystemConfig.StaffLateCutMode.MONTH,
            weekly_holidays=[],
            holiday_dates=[],
        )

    def mark(self, day, status=StaffAttendance.Status.LATE):
        StaffAttendance.objects.create(
            staff_id=self.teacher.public_id,
            staff_type=StaffAttendance.StaffType.TEACHER,
            teacher=self.teacher,
            date=day,
            status=status,
        )

    def cut(self, month=6, year=2026):
        return SalaryViewSet._late_cut(self.teacher, month, year)

    def test_any_three_late_days_in_the_month_cut_one_hajira(self):
        for day in (1, 2, 3):
            self.mark(date(2026, 6, day))

        result = self.cut()

        self.assertEqual(result["late"], 3)
        self.assertEqual(result["cutDays"], 1)
        self.assertEqual(result["amount"], 1000)

    def test_the_cut_repeats_in_three_day_blocks(self):
        for day in (1, 2, 3, 8, 9, 10):
            self.mark(date(2026, 6, day))

        result = self.cut()

        self.assertEqual(result["late"], 6)
        self.assertEqual(result["cutDays"], 2)
        self.assertEqual(result["amount"], 2000)

    def test_two_late_days_do_not_reach_the_threshold(self):
        for day in (1, 2):
            self.mark(date(2026, 6, day))

        self.assertEqual(self.cut()["cutDays"], 0)
        self.assertEqual(self.cut()["amount"], 0)

    def test_consecutive_mode_needs_a_run(self):
        self.config.staff_late_cut_mode = SystemConfig.StaffLateCutMode.CONSECUTIVE
        self.config.save()
        for day in (1, 2, 4):
            self.mark(date(2026, 6, day))

        self.assertEqual(self.cut()["cutDays"], 0)

        self.mark(date(2026, 6, 3))
        self.assertEqual(self.cut()["cutDays"], 1)

    def test_consecutive_mode_repeats_after_six_late_days(self):
        self.config.staff_late_cut_mode = SystemConfig.StaffLateCutMode.CONSECUTIVE
        self.config.save()
        for day in (1, 2, 3, 4, 5, 6):
            self.mark(date(2026, 6, day))

        self.assertEqual(self.cut()["cutDays"], 2)

    def test_consecutive_mode_skips_holidays_inside_a_run(self):
        self.config.staff_late_cut_mode = SystemConfig.StaffLateCutMode.CONSECUTIVE
        self.config.staff_late_days_per_cut = 2
        self.config.weekly_holidays = ["Tue"]
        self.config.save()
        # 2026-06-01 is Monday, 02 is the weekly holiday, 03 is Wednesday.
        self.mark(date(2026, 6, 1))
        self.mark(date(2026, 6, 3))

        result = self.cut()

        self.assertEqual(result["cutDays"], 1)
        self.assertEqual(result["amount"], 1000)

    def test_zero_turns_the_cut_off(self):
        self.config.staff_late_days_per_cut = 0
        self.config.save()
        for day in (1, 2, 3, 4, 5, 6):
            self.mark(date(2026, 6, day))

        self.assertEqual(self.cut()["cutDays"], 0)
        self.assertEqual(self.cut()["amount"], 0)

    def test_per_day_override_wins_over_basic(self):
        self.teacher.per_day_salary = 1500
        self.teacher.save(update_fields=["per_day_salary"])
        for day in (1, 2, 3):
            self.mark(date(2026, 6, day))

        self.assertEqual(self.cut()["amount"], 1500)
