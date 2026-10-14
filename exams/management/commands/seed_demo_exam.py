"""Demo Half-Yearly Exam 2026 (Class 6-10): subjects with CQ/MCQ splits + marks.

Idempotent — skips classes that already have this exam.

    python manage.py seed_demo_exam
"""

import random
from datetime import date

from django.core.management.base import BaseCommand
from django.db import transaction


EXAM_NAME = "Half-Yearly Exam 2026"
EXAM_DATE = date(2026, 9, 20)

# class -> [(subject, full, pass, cq_full, cq_pass, mcq_full, mcq_pass, rule)]
SUBJECTS = {
    "Class 6": [
        ("Bangla 1st Paper", 100, 33, 70, 23, 30, 10, "separate"),
        ("English 1st Paper", 100, 33, 70, 23, 30, 10, "separate"),
        ("Mathematics", 100, 33, 0, 0, 0, 0, "separate"),
        ("Science", 100, 33, 70, 23, 30, 10, "separate"),
        ("Religion", 100, 33, 0, 0, 0, 0, "separate"),
        ("ICT", 50, 17, 25, 8, 25, 8, "separate"),
    ],
    "Class 7": [
        ("Bangla 1st Paper", 100, 33, 70, 23, 30, 10, "separate"),
        ("English 1st Paper", 100, 33, 70, 23, 30, 10, "separate"),
        ("Mathematics", 100, 33, 0, 0, 0, 0, "separate"),
        ("Science", 100, 33, 70, 23, 30, 10, "separate"),
        ("Religion", 100, 33, 0, 0, 0, 0, "separate"),
        ("ICT", 50, 17, 25, 8, 25, 8, "separate"),
    ],
    "Class 8": [
        ("Bangla 1st Paper", 100, 33, 70, 23, 30, 10, "separate"),
        ("English 1st Paper", 100, 33, 70, 23, 30, 10, "separate"),
        ("Mathematics", 100, 33, 0, 0, 0, 0, "separate"),
        ("Science", 100, 33, 70, 23, 30, 10, "separate"),
        ("Religion", 100, 33, 0, 0, 0, 0, "separate"),
        ("ICT", 50, 17, 25, 8, 25, 8, "separate"),
    ],
    "Class 9": [
        ("Bangla 1st Paper", 100, 33, 70, 23, 30, 10, "separate"),
        ("English 1st Paper", 100, 33, 70, 23, 30, 10, "separate"),
        ("Mathematics", 100, 33, 0, 0, 0, 0, "separate"),
        ("Physics", 100, 33, 75, 25, 25, 8, "separate"),
        ("Chemistry", 100, 33, 75, 25, 25, 8, "separate"),
        ("Religion", 100, 33, 0, 0, 0, 0, "separate"),
    ],
    "Class 10": [
        ("Bangla 1st Paper", 100, 33, 70, 23, 30, 10, "separate"),
        ("English 1st Paper", 100, 33, 70, 23, 30, 10, "separate"),
        ("Mathematics", 100, 33, 0, 0, 0, 0, "separate"),
        ("Physics", 100, 33, 75, 25, 25, 8, "separate"),
        ("Chemistry", 100, 33, 75, 25, 25, 8, "separate"),
        ("Religion", 100, 33, 0, 0, 0, 0, "separate"),
    ],
}


class Command(BaseCommand):
    help = "Seed demo Half-Yearly Exam 2026 with CQ/MCQ marks (published)."

    def handle(self, *args, **options):
        rng = random.Random(7)
        from academics.models import Unit
        from exams.models import ExamSubject, Exam, ResultEntry
        from students.models import Student

        with transaction.atomic():
            n_exams = n_marks = 0
            for label, subs in SUBJECTS.items():
                unit = Unit.objects.filter(label=label).first()
                if not unit:
                    continue
                if Exam.objects.filter(name=EXAM_NAME, unit=unit).exists():
                    continue
                exam = Exam.objects.create(
                    name=EXAM_NAME, exam_date=EXAM_DATE, unit=unit,
                    status=Exam.Status.DRAFT,
                )
                created_subs = []
                for name, full, passed, cq_f, cq_p, mcq_f, mcq_p, rule in subs:
                    created_subs.append(ExamSubject.objects.create(
                        exam=exam, name=name, full_marks=full, pass_marks=passed,
                        cq_full=cq_f, cq_pass=cq_p, mcq_full=mcq_f, mcq_pass=mcq_p,
                        pass_rule=rule,
                    ))
                exam.full_marks = sum(float(s.full_marks) for s in created_subs)
                exam.pass_marks = sum(float(s.pass_marks) for s in created_subs)
                exam.save(update_fields=["full_marks", "pass_marks"])
                bulk = []
                for st in Student.objects.filter(unit=unit, status="active"):
                    ability = rng.gauss(0.62, 0.16)  # student calibre 0..1-ish
                    for sub in created_subs:
                        r = rng.random()
                        if r < 0.03:
                            bulk.append(ResultEntry(
                                exam=exam, student=st, subject=sub, subject_name=sub.name,
                                student_name=st.name, cq_marks=0, mcq_marks=0,
                                marks_obtained=0, absent=True,
                            ))
                            continue
                        frac = min(1.0, max(0.08, ability + rng.gauss(0, 0.12)))
                        total = round(float(sub.full_marks) * frac)
                        if sub.has_split:
                            mcq = min(int(float(sub.mcq_full)), round(float(sub.mcq_full) * min(1.0, frac + rng.gauss(0, 0.1))))
                            cq = max(0, total - mcq)
                            # keep inside bars most of the time
                            cq = min(cq, int(float(sub.cq_full)))
                        else:
                            cq, mcq = total, 0
                        bulk.append(ResultEntry(
                            exam=exam, student=st, subject=sub, subject_name=sub.name,
                            student_name=st.name, cq_marks=cq, mcq_marks=mcq,
                            marks_obtained=cq + mcq, absent=False,
                        ))
                ResultEntry.objects.bulk_create(bulk, ignore_conflicts=True)
                n_marks += len(bulk)
                exam.status = Exam.Status.PUBLISHED
                exam.save(update_fields=["status"])
                n_exams += 1
        self.stdout.write(self.style.SUCCESS(
            f"Seeded {n_exams} exams, {n_marks} subject marks (published)."
        ))
