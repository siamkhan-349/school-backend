"""Demo class routine + one exam routine. Idempotent — skips if routines exist.

    python manage.py seed_demo_routine
"""

from django.core.management.base import BaseCommand


PERIODS = [
    ("08:00", "08:45"),
    ("08:45", "09:30"),
    ("09:45", "10:30"),
    ("10:30", "11:15"),
    ("11:30", "12:15"),
    ("12:15", "13:00"),
]
SUBJECTS_BY_DAY = {
    "Sat": ["Bangla 1st Paper", "English 1st Paper", "Mathematics", "Science", "Religion", "ICT"],
    "Sun": ["English 2nd Paper", "Mathematics", "Bangla 2nd Paper", "Bangladesh and Global Studies", "Science", "ICT"],
    "Mon": ["Mathematics", "Bangla 1st Paper", "English 1st Paper", "Religion", "Science", "Physical Education"],
    "Tue": ["English 1st Paper", "Science", "Mathematics", "Bangla 2nd Paper", "ICT", "Career Education"],
    "Wed": ["Bangla 1st Paper", "Mathematics", "English 2nd Paper", "Science", "Bangladesh and Global Studies", "Religion"],
    "Thu": ["Mathematics", "English 1st Paper", "Bangla 1st Paper", "ICT", "Science", "Mathematics"],
}
# Primary classes rotate their own fewer subjects across the same 6 periods.
PRIMARY_SUBJECTS = {
    "Class 1": ["Bangla", "English", "Mathematics"],
    "Class 2": ["Bangla", "English", "Mathematics"],
    "Class 3": ["Bangla", "English", "Mathematics", "Religion", "Bangladesh and Global Studies"],
    "Class 4": ["Bangla", "English", "Mathematics", "Religion", "Bangladesh and Global Studies", "Science"],
    "Class 5": ["Bangla", "English", "Mathematics", "Religion", "Bangladesh and Global Studies", "Science"],
}


def day_subjects(label, day_index):
    if label in PRIMARY_SUBJECTS:
        pool = PRIMARY_SUBJECTS[label]
        return [pool[(day_index + p) % len(pool)] for p in range(len(PERIODS))]
    return SUBJECTS_BY_DAY[["Sat", "Sun", "Mon", "Tue", "Wed", "Thu"][day_index]]
EXAM_ROWS = [
    # date, start, end, subjects
    ("2026-12-13", "10:00", "13:00", ["Bangla 1st Paper"]),
    ("2026-12-14", "10:00", "13:00", ["English 1st Paper"]),
    ("2026-12-15", "10:00", "13:00", ["Mathematics"]),
    ("2026-12-16", "10:00", "13:00", ["Science", "Bangladesh and Global Studies"]),
    ("2026-12-17", "10:00", "12:00", ["Religion", "ICT"]),
]


class Command(BaseCommand):
    help = "Seed demo class routine (Class 1-10) + annual exam routine."

    def handle(self, *args, **options):
        from datetime import date as _date
        from academics.models import Routine, Subject, Unit
        from staff.models import Teacher

        if Routine.objects.exists():
            self.stdout.write("Routines already exist — skipping.")
            return

        teachers = list(Teacher.objects.filter(kind="teacher", status="active").order_by("id"))
        units = {u.label: u for u in Unit.objects.filter(label__in=[f"Class {n}" for n in range(1, 11)])}

        def pick_subject(unit, label):
            row = Subject.objects.filter(unit=unit, label__iexact=label).first()
            if row:
                return row
            return Subject.objects.create(
                unit=unit, label=label, category="subject", unit_name=unit.label)

        ti = 0
        n = 0
        days = ["Sat", "Sun", "Mon", "Tue", "Wed", "Thu"]
        for label, unit in units.items():
            for di, day in enumerate(days):
                for (start, end), sub in zip(PERIODS, day_subjects(label, di)):
                    subject = pick_subject(unit, sub)
                    teacher = teachers[ti % len(teachers)] if teachers else None
                    ti += 1
                    Routine.objects.create(
                        unit=unit, section=None, subject=subject, teacher=teacher,
                        room=f"R-{label.split()[-1]}0{(ti % 4) + 1}",
                        day=day, start_time=start, end_time=end,
                        status="active", routine_type="class",
                    )
                    n += 1
        for raw_date, start, end, subs in EXAM_ROWS:
            d = _date.fromisoformat(raw_date)
            day = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][d.weekday()]
            for label, unit in units.items():
                existing = {s.label for s in Subject.objects.filter(unit=unit)}
                subs_t = [s for s in subs if s in existing]
                if not subs_t:
                    continue
                first = None
                for sub in subs_t:
                    subject = pick_subject(unit, sub)
                    if first is None:
                        first = subject
                Routine.objects.create(
                    unit=unit, section=None, subject=first,
                    extra_subjects=[s for s in subs if s != first.label],
                    teacher=teachers[0] if teachers else None,
                    extra_teachers=[t.public_id for t in teachers[1:3] if t.public_id],
                    room="Exam Hall", title="Annual Exam 2026",
                    day=day, date=d, start_time=start, end_time=end,
                    status="active", routine_type="exam",
                )
                n += 1
        self.stdout.write(self.style.SUCCESS(f"Seeded {n} routine rows (class + Annual Exam 2026)."))
