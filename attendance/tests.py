from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

import datetime

from academics.models import Unit
from accounts.models import User
from attendance.frontend_views import serialize_list
from attendance.holidays import class_late_threshold, late_threshold, staff_late_threshold, staff_school_end
from attendance.models import StudentAttendance
from core.models import Module, Subscription, SystemConfig
from staff.models import Teacher
from students.models import Student


class LateThresholdTests(TestCase):
    """Late = start + grace minutes: per class for students, separate for staff.

    Student grace follows each class's own start time, so a fixed clock time
    can never fit every class. Staff grace is its own value counted from the
    school start — a teacher's late time does not have to match the
    students'.
    """

    def setUp(self):
        SystemConfig.objects.create(
            pk=1,
            platform_name="Test School",
            school_start_time="08:00",
            late_minutes=15,
            staff_late_minutes=10,
        )

    def test_student_school_wide_rule_is_start_plus_student_grace(self):
        self.assertEqual(class_late_threshold(None), "08:15")

    def test_staff_rule_is_start_plus_staff_grace(self):
        self.assertEqual(late_threshold(), "08:10")

    def test_student_and_staff_graces_stay_independent(self):
        config = SystemConfig.objects.get(pk=1)
        config.late_minutes = 5
        config.staff_late_minutes = 20
        config.save()
        self.assertEqual(class_late_threshold(None), "08:05")
        self.assertEqual(late_threshold(), "08:20")

    def test_class_inherits_school_grace_from_its_own_start(self):
        unit = Unit.objects.create(label="Morning Shift", start_time=datetime.time(9, 0))
        self.assertEqual(class_late_threshold(unit), "09:15")

    def test_class_grace_override_wins(self):
        unit = Unit.objects.create(
            label="Tight", start_time=datetime.time(9, 0), late_minutes=5
        )
        self.assertEqual(class_late_threshold(unit), "09:05")

    def test_class_without_hours_uses_school_rule(self):
        unit = Unit.objects.create(label="No Hours")
        self.assertEqual(class_late_threshold(unit), "08:15")

    def test_staff_grace_ignores_class_rules(self):
        unit = Unit.objects.create(
            label="Morning Shift", start_time=datetime.time(9, 0), late_minutes=25
        )
        self.assertEqual(class_late_threshold(unit), "09:25")
        self.assertEqual(late_threshold(), "08:10")

    def test_zero_grace_means_late_at_start(self):
        unit = Unit.objects.create(
            label="Exact", start_time=datetime.time(10, 0), late_minutes=0
        )
        self.assertEqual(class_late_threshold(unit), "10:00")

    def test_class_grace_without_hours_counts_from_school_start(self):
        unit = Unit.objects.create(label="Late Start Only", late_minutes=30)
        self.assertEqual(class_late_threshold(unit), "08:30")

    def test_legacy_absolute_late_time_still_used_without_a_start(self):
        config = SystemConfig.objects.get(pk=1)
        config.school_start_time = ""
        config.late_time = "08:15"
        config.save()
        self.assertEqual(late_threshold(), "08:15")


class DayRowClassStartTests(TestCase):
    """The day sheet carries each row's class start.

    The Late Alert SMS counts a student's minutes late from the class's own
    start — a fixed school start would report nonsense for an 11:00 shift.
    """

    def make_record(self, label, start, status="late", entry=None):
        unit = Unit.objects.create(label=label, start_time=start)
        student = Student.objects.create(name=f"Kid {label}", unit=unit)
        StudentAttendance.objects.create(
            student=student,
            unit=unit,
            date=datetime.date(2026, 1, 5),
            status=status,
            entry_time=entry,
        )

    def test_day_row_carries_the_class_start(self):
        self.make_record("Morning Shift", datetime.time(9, 0), entry=datetime.time(9, 20))
        rows = serialize_list(
            StudentAttendance.objects.select_related("student", "unit", "section")
        )
        self.assertEqual(rows[0]["classStart"], "09:00")

    def test_row_without_class_hours_has_blank_class_start(self):
        self.make_record("No Hours", None, status="present")
        rows = serialize_list(
            StudentAttendance.objects.select_related("student", "unit", "section")
        )
        self.assertEqual(rows[0]["classStart"], "")


class StaffPerPersonTimingTests(TestCase):
    """Per-person staff timing: a teacher's own base time can replace the
    school start, like classes — off by default and never forced."""

    def setUp(self):
        SystemConfig.objects.create(
            pk=1,
            platform_name="Test School",
            school_start_time="08:00",
            school_end_time="14:00",
            staff_late_minutes=15,
            staff_own_times=False,
        )

    def set_own_times(self, value):
        SystemConfig.objects.filter(pk=1).update(staff_own_times=value)

    def test_off_keeps_the_school_start_for_everyone(self):
        teacher = Teacher.objects.create(
            name="Shift Teacher", base_time=datetime.time(10, 0)
        )
        self.assertEqual(staff_late_threshold(teacher), "08:15")
        self.assertEqual(staff_late_threshold(None), "08:15")

    def test_on_counts_the_persons_own_base_time(self):
        self.set_own_times(True)
        teacher = Teacher.objects.create(
            name="Shift Teacher", base_time=datetime.time(10, 0)
        )
        self.assertEqual(staff_late_threshold(teacher), "10:15")

    def test_on_without_a_base_time_falls_back_to_school(self):
        self.set_own_times(True)
        teacher = Teacher.objects.create(name="No Base Time")
        self.assertEqual(staff_late_threshold(teacher), "08:15")

    def test_exit_window_off_keeps_the_school_end(self):
        teacher = Teacher.objects.create(
            name="Shift Teacher", end_time=datetime.time(16, 0)
        )
        self.assertEqual(staff_school_end(teacher), "14:00")
        self.assertEqual(staff_school_end(None), "14:00")

    def test_exit_window_on_uses_the_persons_own_end(self):
        self.set_own_times(True)
        teacher = Teacher.objects.create(
            name="Shift Teacher", end_time=datetime.time(16, 0)
        )
        self.assertEqual(staff_school_end(teacher), "16:00")

    def test_exit_window_on_without_own_end_falls_back_to_school(self):
        self.set_own_times(True)
        teacher = Teacher.objects.create(name="No Own End")
        self.assertEqual(staff_school_end(teacher), "14:00")


class RecentAttendanceFeedTests(TestCase):
    """The dashboard feed answers "in or out?" and surfaces the newest punch.

    One daily row holds both card reads, so an exit tap only updates the
    existing row — the feed has to put that row first even though its date/id
    did not change, and label the row with the action that just happened.
    """

    def setUp(self):
        cache.clear()
        Subscription.objects.all().delete()
        Module.objects.all().delete()
        Module.objects.create(
            key="attendance",
            name="Attendance",
            category=Module.Category.ACADEMIC,
            status=Module.Status.ACTIVE,
        )
        Subscription.objects.create(
            status=Subscription.Status.ACTIVE,
            enabled_modules=["core", "attendance"],
        )
        self.unit = Unit.objects.create(label="Feed Class")
        self.first = Student.objects.create(name="First Student", unit=self.unit)
        self.second = Student.objects.create(name="Second Student", unit=self.unit)
        self.admin = User.objects.create_user(
            "feed-admin", "pw", name="Feed Admin", role=User.Role.ADMIN
        )
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def make_record(self, student, day, entry=None, exit=None):
        return StudentAttendance.objects.create(
            student=student,
            unit=self.unit,
            section=student.section,
            date=day,
            status=StudentAttendance.Status.PRESENT,
            entry_time=entry,
            exit_time=exit,
        )

    def get_feed(self):
        response = self.client.get("/attendance", {"limit": 10})
        self.assertEqual(response.status_code, 200, response.data)
        return response.json()["data"]

    def test_latest_updated_row_is_first_and_reports_the_last_action(self):
        older_day = self.make_record(
            self.first,
            datetime.date(2026, 10, 30),
            entry=datetime.time(7, 35),
            exit=datetime.time(12, 40),
        )
        newer_day = self.make_record(
            self.second,
            datetime.date(2026, 10, 31),
            entry=datetime.time(7, 40),
        )
        # Simulate the exit tap on yesterday's row: its updated_at moves past
        # today's row even though its date and id stayed the same.
        StudentAttendance.objects.filter(pk=older_day.pk).update(
            updated_at=timezone.now()
        )

        rows = self.get_feed()

        self.assertEqual(rows[0]["id"], older_day.public_id)
        self.assertEqual(rows[0]["lastAction"], "out")
        self.assertEqual(rows[1]["id"], newer_day.public_id)
        self.assertEqual(rows[1]["lastAction"], "in")

    def test_a_row_without_a_card_punch_has_no_action(self):
        self.make_record(
            self.first,
            datetime.date(2026, 10, 31),
            entry=None,
            exit=None,
        )

        rows = self.get_feed()

        self.assertEqual(rows[0]["lastAction"], "")
