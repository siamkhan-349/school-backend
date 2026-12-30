from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

import datetime

from academics.models import Section, Unit
from accounts.models import User
from attendance.frontend_views import serialize_list
from attendance.holidays import (
    class_late_threshold,
    class_times,
    is_after_close,
    late_threshold,
    staff_late_threshold,
    staff_school_end,
)
from attendance.models import StaffAttendance, StudentAttendance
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

    def test_section_hours_override_class_and_school(self):
        unit = Unit.objects.create(
            label="Class Six",
            start_time=datetime.time(8, 0),
            end_time=datetime.time(12, 0),
        )
        section = Section.objects.create(
            unit=unit,
            label="2nd Shift",
            start_time=datetime.time(14, 0),
            end_time=datetime.time(17, 0),
        )
        self.assertEqual(
            class_times(unit, section=section), ("14:00", "17:00")
        )
        # A section with no override (or a class with no sections) keeps class hours.
        plain = Section.objects.create(unit=unit, label="A")
        self.assertEqual(class_times(unit, section=plain), ("08:00", "12:00"))
        self.assertEqual(class_times(unit), ("08:00", "12:00"))

    def test_section_blank_sides_inherit_class_hours_independently(self):
        unit = Unit.objects.create(
            label="Class Seven",
            start_time=datetime.time(8, 0),
            end_time=datetime.time(12, 0),
        )
        late_start = Section.objects.create(
            unit=unit, label="A", start_time=datetime.time(9, 0)
        )
        early_end = Section.objects.create(
            unit=unit, label="B", end_time=datetime.time(11, 0)
        )
        self.assertEqual(
            class_times(unit, section=late_start), ("09:00", "12:00")
        )
        self.assertEqual(
            class_times(unit, section=early_end), ("08:00", "11:00")
        )

    def test_section_late_threshold_inherits_grace_from_class(self):
        unit = Unit.objects.create(
            label="Class Eight",
            start_time=datetime.time(8, 0),
            late_minutes=10,
        )
        section = Section.objects.create(
            unit=unit, label="A", start_time=datetime.time(9, 0)
        )
        self.assertEqual(class_late_threshold(unit, section=section), "09:10")
        section.late_minutes = 5
        section.save()
        self.assertEqual(class_late_threshold(unit, section=section), "09:05")

    def test_section_without_start_uses_class_start_with_section_grace(self):
        unit = Unit.objects.create(
            label="Class Nine",
            start_time=datetime.time(8, 0),
            late_minutes=10,
        )
        section = Section.objects.create(
            unit=unit, label="A", late_minutes=25
        )
        self.assertEqual(class_late_threshold(unit, section=section), "08:25")

    def test_section_end_closes_only_its_own_day(self):
        unit = Unit.objects.create(
            label="Class Ten",
            start_time=datetime.time(8, 0),
            end_time=datetime.time(14, 0),
        )
        early = Section.objects.create(
            unit=unit, label="Morning", end_time=datetime.time(11, 0)
        )
        late = Section.objects.create(
            unit=unit, label="Evening", end_time=datetime.time(16, 0)
        )
        self.assertTrue(is_after_close(unit, now="11:30", section=early))
        self.assertFalse(is_after_close(unit, now="11:30", section=late))
        self.assertFalse(is_after_close(unit, now="11:30"))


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

    def test_day_row_carries_the_section_start_when_set(self):
        unit = Unit.objects.create(label="Evening Shift", start_time=datetime.time(8, 0))
        section = Section.objects.create(
            unit=unit, label="2nd Shift", start_time=datetime.time(13, 0)
        )
        student = Student.objects.create(name="Shift Kid", unit=unit, section=section)
        StudentAttendance.objects.create(
            student=student,
            unit=unit,
            section=section,
            date=datetime.date(2026, 1, 5),
            status="present",
            entry_time=datetime.time(13, 20),
        )
        rows = serialize_list(
            StudentAttendance.objects.select_related("student", "unit", "section")
        )
        self.assertEqual(rows[0]["classStart"], "13:00")


class SectionTimingTapTests(TestCase):
    """Card tap late rule follows the student's section timing."""

    def setUp(self):
        SystemConfig.objects.create(
            pk=1,
            platform_name="Test School",
            school_start_time="08:00",
            school_end_time="14:00",
            late_minutes=15,
            weekly_holidays=[],
            holiday_dates=[],
        )
        self.unit = Unit.objects.create(
            label="Class Six",
            start_time=datetime.time(8, 0),
            end_time=datetime.time(14, 0),
            late_minutes=10,
        )
        self.section = Section.objects.create(
            unit=self.unit,
            label="2nd Shift",
            start_time=datetime.time(10, 0),
            late_minutes=5,
        )
        self.student = Student.objects.create(
            name="Shift Student",
            unit=self.unit,
            section=self.section,
            card_id="card-shift-1",
        )
        admin = User.objects.create_user(
            "tap-admin", "pw", name="Tap Admin", role=User.Role.ADMIN
        )
        self.client = APIClient()
        self.client.force_authenticate(admin)

    def tap(self, day, at):
        response = self.client.post(
            "/attendance/tap",
            {"cardId": "card-shift-1", "date": day, "at": at},
        )
        self.assertEqual(response.status_code, 200, response.json())
        return response.json()["data"]

    def test_tap_before_section_grace_cutoff_is_present(self):
        data = self.tap("2026-11-02", "10:04")
        self.assertEqual(data["status"], "present")

    def test_tap_after_section_grace_is_late(self):
        data = self.tap("2026-11-03", "10:06")
        self.assertEqual(data["status"], "late")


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


class AutoDayCloseTests(TestCase):
    """Auto day close: off by default, end-of-day aware, never overwrites.

    The switch is the whole point — a school that wants to keep closing by
    hand must get exactly the old behaviour, so every test here starts by
    proving nothing happens while it is off.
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
        self.config = SystemConfig.objects.create(
            pk=1,
            platform_name="Test School",
            school_start_time="08:00",
            school_end_time="14:00",
            auto_close_enabled=False,
            auto_close_minutes=0,
        )
        self.unit = Unit.objects.create(label="Class Six", public_id="class_six_test")
        self.present = Student.objects.create(name="There", unit=self.unit)
        self.missing = Student.objects.create(name="Missing", unit=self.unit)
        self.admin = User.objects.create_user(
            "close-admin", "pw", name="Close Admin", role=User.Role.ADMIN
        )
        self.client = APIClient()
        self.client.force_authenticate(self.admin)
        self.day = datetime.date(2026, 11, 2)  # a Monday, not a holiday

    def enable(self, minutes=0):
        SystemConfig.objects.filter(pk=1).update(
            auto_close_enabled=True,
            auto_close_minutes=minutes,
            weekly_holidays=[],
            holiday_dates=[],
        )

    def test_switch_off_means_the_lazy_trigger_does_nothing(self):
        from attendance.autoclose import close_pending_days

        self.assertEqual(close_pending_days(), {})
        self.assertFalse(
            StudentAttendance.objects.filter(student=self.missing).exists()
        )

    def test_missing_student_becomes_absent_and_a_saved_row_is_untouched(self):
        from attendance.autoclose import close_day

        StudentAttendance.objects.create(
            student=self.present,
            unit=self.unit,
            date=self.day,
            status=StudentAttendance.Status.LATE,
        )
        result = close_day(self.day, units=[self.unit], force=True)

        self.assertEqual(result, {"absent": 1, "holiday": 0})
        self.assertEqual(
            StudentAttendance.objects.get(student=self.missing, date=self.day).status,
            StudentAttendance.Status.ABSENT,
        )
        # A manual decision (late) is never overwritten by a close.
        self.assertEqual(
            StudentAttendance.objects.get(student=self.present, date=self.day).status,
            StudentAttendance.Status.LATE,
        )

    def test_a_holiday_is_stamped_holiday_never_absent(self):
        from attendance.autoclose import close_day

        SystemConfig.objects.filter(pk=1).update(weekly_holidays=["Mon"])
        result = close_day(self.day, units=[self.unit], force=True)

        self.assertEqual(result, {"absent": 0, "holiday": 2})
        self.assertEqual(
            StudentAttendance.objects.get(student=self.missing, date=self.day).status,
            StudentAttendance.Status.HOLIDAY,
        )

    def test_close_waits_for_the_end_of_the_day_plus_the_grace(self):
        from attendance.holidays import is_after_close

        # School ends 14:00; with a 0-minute grace a 13:59 clock is still
        # open and 14:00 has closed. The clock is the SCHOOL's local clock.
        self.assertFalse(is_after_close(self.unit, now="13:59", grace=0))
        self.assertTrue(is_after_close(self.unit, now="14:00", grace=0))
        self.assertFalse(is_after_close(self.unit, now="14:29", grace=30))
        self.assertTrue(is_after_close(self.unit, now="14:30", grace=30))

    def test_a_class_with_its_own_end_time_closes_on_its_own_clock(self):
        from attendance.holidays import is_after_close

        late_class = Unit.objects.create(
            label="Evening",
            public_id="class_evening_test",
            start_time=datetime.time(15, 0),
            end_time=datetime.time(19, 0),
        )
        self.assertFalse(is_after_close(late_class, now="14:30", grace=0))
        self.assertTrue(is_after_close(late_class, now="19:00", grace=0))

    def test_a_class_with_no_hours_at_all_never_auto_closes(self):
        from attendance.holidays import is_after_close

        SystemConfig.objects.filter(pk=1).update(school_end_time="")
        no_hours = Unit.objects.create(label="No Hours", public_id="class_nohours_test")
        self.assertFalse(is_after_close(no_hours, now="23:00", grace=0))

    def test_force_closes_before_the_end_time(self):
        from attendance.autoclose import close_day

        result = close_day(self.day, units=[self.unit], force=True)
        self.assertEqual(result["absent"], 2)

    def test_section_close_does_not_touch_the_rest_of_the_class(self):
        sec_a = Section.objects.create(unit=self.unit, label="A")
        sec_b = Section.objects.create(unit=self.unit, label="B")
        kid_a = Student.objects.create(name="Kid A", unit=self.unit, section=sec_a)
        kid_b = Student.objects.create(name="Kid B", unit=self.unit, section=sec_b)
        response = self.client.post(
            "/attendance/close-day",
            {
                "date": self.day.isoformat(),
                "classId": self.unit.public_id,
                "sectionId": sec_a.public_id,
                "force": True,
            },
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(
            StudentAttendance.objects.filter(student=kid_a, date=self.day).exists()
        )
        self.assertFalse(
            StudentAttendance.objects.filter(student=kid_b, date=self.day).exists()
        )

    def test_today_close_waits_for_each_sections_own_end_time(self):
        from unittest.mock import patch

        from attendance.autoclose import close_day

        self.enable(minutes=0)
        sec_early = Section.objects.create(
            unit=self.unit, label="Morning", end_time=datetime.time(11, 0)
        )
        sec_late = Section.objects.create(
            unit=self.unit, label="Evening", end_time=datetime.time(16, 0)
        )
        early_kid = Student.objects.create(
            name="Early Kid", unit=self.unit, section=sec_early
        )
        late_kid = Student.objects.create(
            name="Late Kid", unit=self.unit, section=sec_late
        )
        when = datetime.datetime(2026, 11, 2, 11, 30)
        with patch("attendance.autoclose.local_today", return_value=self.day), patch(
            "attendance.autoclose.local_now", return_value=when
        ):
            result = close_day(self.day, force=False)
        self.assertEqual(result, {"absent": 1, "holiday": 0})
        self.assertEqual(
            StudentAttendance.objects.get(student=early_kid, date=self.day).status,
            StudentAttendance.Status.ABSENT,
        )
        self.assertFalse(
            StudentAttendance.objects.filter(student=late_kid).exists()
        )

    def test_holiday_days_are_not_counted_as_leave_in_the_summary(self):
        StudentAttendance.objects.create(
            student=self.present,
            unit=self.unit,
            date=self.day,
            status=StudentAttendance.Status.HOLIDAY,
        )
        raw = self.client.get("/attendance/summary").json()["data"]
        row = next(r for r in raw if r["date"] == self.day.isoformat())
        self.assertEqual(row["holiday"], 1)
        self.assertEqual(row["leave"], 0)

    def test_roster_default_uses_only_this_days_row(self):
        # Yesterday the student was absent; today is a fresh day with no row.
        yesterday = self.day - datetime.timedelta(days=1)
        StudentAttendance.objects.create(
            student=self.present,
            unit=self.unit,
            date=yesterday,
            status=StudentAttendance.Status.ABSENT,
        )
        response = self.client.get(
            "/attendance", {"date": self.day.isoformat(), "unitId": self.unit.public_id}
        )
        payload = response.json()
        rows = payload["data"] if response.status_code == 200 else payload
        row = next(r for r in rows if r.get("studentId") == str(self.present.pk))
        self.assertEqual(row["status"], "present")


class StaffDayCloseTests(TestCase):
    """Staff day close is Payroll's own switch — never the student one.

    The two policies must be provably independent: turning the staff switch
    on must not stamp student rows, and turning the student switch on must
    not stamp staff rows.
    """

    def setUp(self):
        cache.clear()
        Subscription.objects.all().delete()
        Module.objects.all().delete()
        for key in ("attendance", "payroll", "staff"):
            Module.objects.create(
                key=key,
                name=key.title(),
                category=Module.Category.ACADEMIC,
                status=Module.Status.ACTIVE,
            )
        Subscription.objects.create(
            status=Subscription.Status.ACTIVE,
            enabled_modules=["core", "attendance", "payroll", "staff"],
        )
        SystemConfig.objects.create(
            pk=1,
            platform_name="Test School",
            school_start_time="08:00",
            school_end_time="14:00",
            auto_close_enabled=False,
            auto_close_minutes=0,
            staff_auto_close_enabled=False,
            staff_auto_close_minutes=0,
            staff_own_times=True,
        )
        self.unit = Unit.objects.create(label="Class Six", public_id="class_six_staff")
        self.student = Student.objects.create(name="Student", unit=self.unit)
        self.there = Teacher.objects.create(name="Present Sir", public_id="t_there")
        self.missing = Teacher.objects.create(name="Missing Sir", public_id="t_missing")
        self.early = Teacher.objects.create(
            name="Early Shift",
            public_id="t_early",
            end_time=datetime.time(10, 0),
        )
        self.day = datetime.date(2026, 11, 2)

    def test_nothing_closes_while_the_staff_switch_is_off(self):
        from attendance.staffclose import close_pending_staff_days

        self.assertEqual(close_pending_staff_days(), {})
        self.assertFalse(StaffAttendance.objects.exists())

    def test_staff_switch_does_not_stamp_students(self):
        from attendance.staffclose import close_staff_day

        SystemConfig.objects.filter(pk=1).update(staff_auto_close_enabled=True)
        close_staff_day(self.day, force=True)

        self.assertTrue(StaffAttendance.objects.exists())
        self.assertFalse(
            StudentAttendance.objects.filter(student=self.student).exists(),
            "the staff close must never write student attendance",
        )

    def test_student_switch_does_not_stamp_staff(self):
        from attendance.autoclose import close_day

        SystemConfig.objects.filter(pk=1).update(auto_close_enabled=True)
        close_day(self.day, units=[self.unit], force=True)

        self.assertTrue(StudentAttendance.objects.exists())
        self.assertFalse(
            StaffAttendance.objects.exists(),
            "the student close must never write staff attendance",
        )

    def test_existing_staff_rows_are_never_overwritten(self):
        from attendance.staffclose import close_staff_day

        StaffAttendance.objects.create(
            staff_id=self.there.public_id,
            staff_type="teacher",
            teacher=self.there,
            date=self.day,
            status=StaffAttendance.Status.LATE,
        )
        result = close_staff_day(self.day, force=True)

        self.assertEqual(result["absent"], 2)  # the other two
        self.assertEqual(
            StaffAttendance.objects.get(
                staff_id=self.there.public_id, date=self.day
            ).status,
            StaffAttendance.Status.LATE,
        )

    def test_a_holiday_stamps_holiday_not_absent(self):
        from attendance.staffclose import close_staff_day

        SystemConfig.objects.filter(pk=1).update(weekly_holidays=["Mon"])
        result = close_staff_day(self.day, force=True)

        self.assertEqual(result, {"absent": 0, "holiday": 3})
        self.assertFalse(
            StaffAttendance.objects.filter(status=StaffAttendance.Status.ABSENT).exists()
        )

    def test_a_person_is_judged_by_their_own_end_time(self):
        from attendance.holidays import school_end_for_staff
        from attendance.staffclose import staff_day_is_over

        self.assertEqual(school_end_for_staff(self.early), "10:00")
        self.assertEqual(school_end_for_staff(self.missing), "14:00")
        # 10:30 on the school clock: the early shift has ended, the 14:00
        # staff have not.
        self.assertTrue(
            staff_day_is_over("teacher", self.early, None, "10:30", 0)
        )
        self.assertFalse(
            staff_day_is_over("teacher", self.missing, None, "10:30", 0)
        )

    def test_close_day_endpoint_closes_staff_only(self):
        client = APIClient()
        client.force_authenticate(
            User.objects.create_user(
                "staff-close-admin", "pw", name="Admin", role=User.Role.ADMIN
            )
        )
        response = client.post(
            "/staff-attendance/close-day",
            {"date": self.day.isoformat(), "force": True},
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.json()["data"]["absent"], 3)
        self.assertFalse(StudentAttendance.objects.exists())




class AttendanceSummaryTests(TestCase):
    """Summary endpoints aggregate in SQL without changing their contracts."""

    def setUp(self):
        cache.clear()
        Subscription.objects.all().delete()
        Module.objects.all().delete()
        for key in ("core", "attendance"):
            Module.objects.create(
                key=key,
                name=key.title(),
                category=Module.Category.ACADEMIC,
                status=Module.Status.ACTIVE,
            )
        Subscription.objects.create(
            status=Subscription.Status.ACTIVE,
            enabled_modules=["core", "attendance"],
        )
        self.client = APIClient()
        admin = User.objects.create_user(
            "summary-admin", "pw", name="Admin", role=User.Role.ADMIN
        )
        self.client.force_authenticate(admin)
        self.unit = Unit.objects.create(label="Class 9", public_id="cls_sum_9")
        self.section = Section.objects.create(label="A", unit=self.unit)
        self.other_unit = Unit.objects.create(
            label="Class 8", public_id="cls_sum_8"
        )

    def _student(self, name, unit=None, status="active"):
        return Student.objects.create(
            name=name, unit=unit or self.unit, section=self.section, status=status
        )

    def _attendance(self, student, day, status, unit=None):
        return StudentAttendance.objects.create(
            student=student,
            unit=unit or self.unit,
            date=day,
            status=status,
        )

    def test_summary_counts_statuses_and_orders_newest_first(self):
        a1 = self._student("Asha")
        a2 = self._student("Babul")
        a3 = self._student("Chitra")
        a4 = self._student("Dilip")
        day1 = datetime.date(2026, 12, 1)
        day2 = datetime.date(2026, 12, 2)
        day3 = datetime.date(2026, 12, 3)
        self._attendance(a1, day1, StudentAttendance.Status.PRESENT)
        self._attendance(a2, day1, StudentAttendance.Status.ABSENT)
        self._attendance(a3, day1, StudentAttendance.Status.LEAVE)
        self._attendance(a4, day1, StudentAttendance.Status.HOLIDAY)
        self._attendance(a1, day2, StudentAttendance.Status.LATE)
        self._attendance(a2, day2, StudentAttendance.Status.PRESENT)
        self._attendance(a3, day2, StudentAttendance.Status.PRESENT)
        self._attendance(a1, day3, StudentAttendance.Status.ABSENT)
        self._attendance(a2, day3, StudentAttendance.Status.ABSENT)

        response = self.client.get(
            "/attendance/summary", {"unitId": self.unit.public_id}
        )

        self.assertEqual(response.status_code, 200, response.data)
        rows = response.json()["data"]
        self.assertEqual([row["date"] for row in rows], [
            "2026-12-03",
            "2026-12-02",
            "2026-12-01",
        ])
        self.assertEqual(rows[0], {
            "date": "2026-12-03",
            "present": 0,
            "absent": 2,
            "late": 0,
            "leave": 0,
            "holiday": 0,
        })
        self.assertEqual(rows[1], {
            "date": "2026-12-02",
            "present": 2,
            "absent": 0,
            "late": 1,
            "leave": 0,
            "holiday": 0,
        })
        self.assertEqual(rows[2], {
            "date": "2026-12-01",
            "present": 1,
            "absent": 1,
            "late": 0,
            "leave": 1,
            "holiday": 1,
        })

        filtered = self.client.get(
            "/attendance/summary",
            {
                "unitId": self.unit.public_id,
                "from": "2026-12-02",
                "to": "2026-12-02",
            },
        )
        self.assertEqual(
            [row["date"] for row in filtered.json()["data"]], ["2026-12-02"]
        )

    def test_summary_caps_at_the_latest_30_dates(self):
        student = self._student("Asha")
        start = datetime.date(2026, 11, 1)
        for offset in range(32):
            self._attendance(
                student,
                start + datetime.timedelta(days=offset),
                StudentAttendance.Status.PRESENT,
            )

        response = self.client.get(
            "/attendance/summary", {"unitId": self.unit.public_id}
        )

        self.assertEqual(response.status_code, 200, response.data)
        rows = response.json()["data"]
        self.assertEqual(len(rows), 30)
        self.assertEqual(rows[0]["date"], "2026-12-02")
        self.assertEqual(rows[-1]["date"], "2026-11-03")

    def test_summary_by_student_counts_roster_and_record_only_rows(self):
        asha = self._student("Asha")
        babul = self._student("Babul")
        chitra = self._student("Chitra")
        dilip = self._student("Dilip", status=Student.Status.LEFT)
        self._attendance(
            asha, datetime.date(2026, 12, 1), StudentAttendance.Status.PRESENT
        )
        self._attendance(
            asha, datetime.date(2026, 12, 2), StudentAttendance.Status.LATE
        )
        self._attendance(
            asha, datetime.date(2026, 12, 3), StudentAttendance.Status.LEAVE
        )
        self._attendance(
            asha, datetime.date(2026, 12, 4), StudentAttendance.Status.HOLIDAY
        )
        self._attendance(
            babul, datetime.date(2026, 12, 1), StudentAttendance.Status.ABSENT
        )
        self._attendance(
            babul, datetime.date(2026, 12, 2), StudentAttendance.Status.PRESENT
        )
        # Dilip left the active roster; his earliest record was in Class 8.
        self._attendance(
            dilip,
            datetime.date(2026, 10, 1),
            StudentAttendance.Status.PRESENT,
            unit=self.other_unit,
        )
        self._attendance(
            dilip,
            datetime.date(2026, 11, 1),
            StudentAttendance.Status.LATE,
        )

        response = self.client.get("/attendance/summary-by-student")

        self.assertEqual(response.status_code, 200, response.data)
        rows = response.json()["data"]
        self.assertEqual(
            [row["studentId"] for row in rows],
            [str(babul.pk), str(asha.pk), str(dilip.pk), str(chitra.pk)],
        )
        by_id = {row["studentId"]: row for row in rows}
        self.assertEqual(by_id[str(asha.pk)]["present"], 1)
        self.assertEqual(by_id[str(asha.pk)]["late"], 1)
        # Leave bucket also absorbs holiday rows, as it always has.
        self.assertEqual(by_id[str(asha.pk)]["leave"], 2)
        self.assertEqual(by_id[str(asha.pk)]["total"], 2)
        self.assertEqual(by_id[str(asha.pk)]["percentage"], 100)
        self.assertEqual(by_id[str(babul.pk)]["absent"], 1)
        self.assertEqual(by_id[str(babul.pk)]["percentage"], 50)
        self.assertEqual(by_id[str(chitra.pk)]["hasRecord"], False)
        self.assertEqual(by_id[str(chitra.pk)]["total"], 0)
        self.assertEqual(by_id[str(dilip.pk)]["classLabel"], "Class 8")
        self.assertEqual(by_id[str(dilip.pk)]["total"], 2)
        self.assertEqual(by_id[str(dilip.pk)]["percentage"], 100)

        filtered = self.client.get(
            "/attendance/summary-by-student",
            {"from": "2026-12-02", "to": "2026-12-02"},
        )
        self.assertEqual(filtered.status_code, 200, filtered.data)
        filtered_ids = {row["studentId"] for row in filtered.json()["data"]}
        self.assertEqual(
            filtered_ids, {str(asha.pk), str(babul.pk), str(chitra.pk)}
        )
