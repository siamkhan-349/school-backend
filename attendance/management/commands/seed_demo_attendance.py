"""Seed demo attendance (staff + optional students) for a month.

Run:
    python manage.py seed_demo_attendance --month 10 --year 2026
    python manage.py seed_demo_attendance --month 10 --year 2026 --students

Idempotent: existing rows for the month are skipped (ignore_conflicts).
"""

import random
from datetime import date, time, timedelta

from django.core.management.base import BaseCommand


HOLIDAYS = {date(2026, 10, 2)}


def school_days(year, month):
    days = []
    d = date(year, month, 1)
    while d.month == month:
        if d.weekday() != 4 and d not in HOLIDAYS:  # Friday off
            days.append(d)
        d += timedelta(days=1)
    return days


class Command(BaseCommand):
    help = "Seed demo attendance for staff (and optionally students) for a month."

    def add_arguments(self, parser):
        parser.add_argument("--month", type=int, default=date.today().month)
        parser.add_argument("--year", type=int, default=date.today().year)
        parser.add_argument("--students", action="store_true", default=False)

    def handle(self, *args, **options):
        rng = random.Random(7)
        month = options["month"]
        year = options["year"]
        days = school_days(year, month)
        from attendance.models import StaffAttendance, StudentAttendance
        from staff.models import Teacher

        # Staff attendance
        teachers = list(Teacher.objects.filter(status="active"))
        n_staff = 0
        bulk = []
        for t in teachers:
            sid = t.public_id
            for d in days:
                r = rng.random()
                if r < 0.94:
                    st = "present"
                elif r < 0.97:
                    st = "late"
                else:
                    st = "absent"
                bulk.append(
                    StaffAttendance(
                        staff_id=sid,
                        staff_type="staff" if t.kind == "staff" else "teacher",
                        teacher=t if t.kind == "teacher" else None,
                        date=d,
                        status=st,
                        entry_time=time(7, rng.randint(20, 59)) if st != "absent" else None,
                        exit_time=time(15, rng.randint(0, 30)) if st != "absent" else None,
                    )
                )
            if len(bulk) >= 2000:
                StaffAttendance.objects.bulk_create(bulk, ignore_conflicts=True)
                n_staff += len(bulk)
                bulk = []
        if bulk:
            StaffAttendance.objects.bulk_create(bulk, ignore_conflicts=True)
            n_staff += len(bulk)
        self.stdout.write(self.style.SUCCESS(f"Staff attendance: {n_staff} rows for {year}-{month:02d}."))

        if options["students"]:
            from students.models import Student

            students = list(Student.objects.filter(status="active"))
            n_stu = 0
            bulk = []
            for s in students:
                for d in days:
                    r = rng.random()
                    if r < 0.88:
                        st, ein, eout = "present", time(7, rng.randint(30, 59)), time(12 + (1 if rng.random() < 0.5 else 0), rng.randint(0, 59))
                    elif r < 0.93:
                        st, ein, eout = "late", time(8, rng.randint(5, 40)), time(13, rng.randint(0, 30))
                    elif r < 0.97:
                        st, ein, eout = "absent", None, None
                    elif r < 0.99:
                        st, ein, eout = "leave", None, None
                    else:
                        st, ein, eout = "holiday", None, None
                    bulk.append(
                        StudentAttendance(
                            student=s,
                            unit=s.unit,
                            section=s.section,
                            date=d,
                            status=st,
                            entry_time=ein,
                            exit_time=eout,
                        )
                    )
                    if len(bulk) >= 2000:
                        StudentAttendance.objects.bulk_create(bulk, ignore_conflicts=True)
                        n_stu += len(bulk)
                        bulk = []
            if bulk:
                StudentAttendance.objects.bulk_create(bulk, ignore_conflicts=True)
                n_stu += len(bulk)
            self.stdout.write(self.style.SUCCESS(f"Student attendance: {n_stu} rows for {year}-{month:02d}."))
