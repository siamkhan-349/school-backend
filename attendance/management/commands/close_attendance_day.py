import datetime

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Close the attendance day: missing students become absent (holiday on holidays)."

    def add_arguments(self, parser):
        parser.add_argument("--date", default="", help="YYYY-MM-DD (default today)")
        parser.add_argument("--class-id", default="", help="Unit public_id (default all)")

    def handle(self, *args, **options):
        import datetime as _dt

        from academics.models import Unit
        from attendance.frontend_views import StudentAttendanceViewSet
        from attendance.holidays import holiday_on
        from students.models import Student
        from attendance.models import StudentAttendance

        raw = (options["date"] or _dt.date.today().isoformat())[:10]
        day = _dt.date.fromisoformat(raw)
        label = holiday_on(day)
        targets = Student.objects.filter(status="active")
        if options["class_id"]:
            unit = Unit.objects.filter(public_id=options["class_id"]).first()
            if not unit:
                self.stderr.write("Class not found.")
                return
            targets = targets.filter(unit=unit)
        absent = holiday = 0
        for student in targets.select_related("unit", "section"):
            if StudentAttendance.objects.filter(student=student, date=day.isoformat()).exists():
                continue
            status = (
                StudentAttendance.Status.HOLIDAY if label
                else StudentAttendance.Status.ABSENT
            )
            StudentAttendance.objects.create(
                student=student, unit=student.unit, section=student.section,
                date=day.isoformat(), status=status,
            )
            if label:
                holiday += 1
            else:
                absent += 1
        _ = (StudentAttendanceViewSet, datetime)
        self.stdout.write(f"{day}: {absent} absent, {holiday} holiday.")
