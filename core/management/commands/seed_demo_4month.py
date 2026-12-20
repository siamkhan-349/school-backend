"""Demo data for a running school: 4 months up to yesterday (2026-10-13).

Wipes transactional demo data first (students, teachers, attendance,
payments, salaries, ledger entries) but keeps logins, classes, settings.

    python manage.py seed_demo_4month

Deterministic (seeded random) — re-running gives the same school.
"""

import random
from datetime import date, time, timedelta

from django.core.management.base import BaseCommand
from django.db import transaction


START = date(2026, 6, 15)
END = date(2026, 10, 13)  # yesterday (today = 2026-10-14)
OPENING_DAY = date(2026, 6, 14)

HOLIDAYS = {
    date(2026, 6, 16),   # school holiday
    date(2026, 8, 15),   # national mourning day
    date(2026, 9, 5),    # eid-e-miladunnabi (approx)
    date(2026, 10, 2),   # puja holiday
}

TEACHERS = [
    # name, designation, kind, basic, allowance
    ("Abdul Malek", "Head Teacher", "teacher", 22000, 3000),
    ("Nasrin Akter", "Assistant Head Teacher", "teacher", 18000, 2500),
    ("Mahmudur Rahman", "Senior Teacher (Math)", "teacher", 16000, 2000),
    ("Shirin Sultana", "Senior Teacher (English)", "teacher", 15500, 2000),
    ("Kamrul Hasan", "Teacher (Bangla)", "teacher", 13500, 1500),
    ("Rina Parvin", "Teacher (Science)", "teacher", 13500, 1500),
    ("Delwar Hossain", "Teacher (ICT)", "teacher", 13000, 1500),
    ("Fatema Begum", "Teacher (Religion)", "teacher", 12000, 1200),
    ("Ariful Islam", "Teacher (Social Science)", "teacher", 12000, 1200),
    ("Mousumi Akter", "Assistant Teacher", "teacher", 10000, 1000),
    ("Jahangir Alam", "Assistant Teacher", "teacher", 9500, 1000),
    ("Sharmin Nahar", "Assistant Teacher", "teacher", 9000, 800),
    ("Anisur Rahman", "Accountant", "staff", 14000, 1500),
    ("Babul Mia", "Office Assistant", "staff", 8000, 500),
]

BOYS = [
    "Rakibul Islam", "Tanvir Ahmed", "Sakib Hasan", "Naimul Hoque", "Fahim Chowdhury",
    "Arman Sheikh", "Ridoy Khan", "Siam Rahman", "Tamim Iqbal", "Jahidul Islam",
    "Mehedi Hasan", "Shanto Mia", "Ratul Das", "Diponkar Saha", "Sourav Ghosh",
    "Imran Nazir", "Hasan Mahmud", "Yeasin Arafat", "Rafid Ahmed", "Sadman Sakib",
    "Tanjid Hossain", "Fardin Khan", "Asif Mahmud", "Rahat Uddin", "Shahriar Nafis",
    "Minhajul Abedin", "Towhidul Islam", "Sazzad Hossain", "Riyad Morshed", "Nabil Chowdhury",
    "Akib Javed", "Farhan Labib", "Samiul Haque", "Wasif Ahmed", "Ishraq Karim",
    "Abdullah Al Mamun", "Saiful Islam", "Rubel Mia", "Emon Sheikh", "Jubayer Ahmed",
    "Shakib Al Hasan", "Mushfiqur Rahim", "Litton Das", "Soumya Sarkar", "Taskin Ahmed",
    "Mustafizur Rahman", "Sabbir Rahman", "Nasir Hossain", "Alauddin Babu", "Kawsar Ahmed",
    "Rasel Mahmud", "Sumon Chandra", "Bipul Hossain", "Omar Faruk", "Abu Bakkar",
    "Usman Goni", "Ali Hossain", "Shohag Mia", "Ripon Das", "Joyanta Kumar",
]
GIRLS = [
    "Mim Akter", "Nusrat Jahan", "Tania Sultana", "Priya Rani", "Sumaiya Islam",
    "Jannatul Ferdous", "Riya Moni", "Sneha Das", "Puja Saha", "Anika Tabassum",
    "Muntaha Noor", "Fariha Tasnim", "Labiba Rahman", "Nabila Akter", "Sadia Afrin",
    "Mahmuda Khatun", "Ishrat Jahan", "Himi Akter", "Tasnia Farin", "Mehrin Chowdhury",
    "Raisa Nanjiba", "Subah Tasnim", "Warda Saif", "Zainab Binte", "Ayesha Siddika",
    "Fatema Tuz Zohra", "Khadija Begum", "Mariam Akter", "Sanjida Islam", "Oishee Ghosh",
    "Sharmin Akter", "Ruma Parvin", "Dipa Rani", "Moumita Das", "Trisha Saha",
    "Nupur Akter", "Brishti Islam", "Shraboni Haque", "Payel Chowdhury", "Mou Biswas",
    "Antora Rahman", "Shanta Islam", "Keya Moni", "Lima Akter", "Sathi Begum",
    "Roksana Parvin", "Salma Khatun", "Nasima Begum", "Halima Tuz", "Asma Ul Husna",
    "Shabnur Akter", "Popy Rani", "Bably Das", "Jhumur Saha", "Kolpona Begum",
]

# class label -> (count, monthly tuition, admission, exam fee)
CLASSES = {
    "Class 1": (38, 250, 1000, 200),
    "Class 2": (36, 250, 1000, 200),
    "Class 3": (36, 300, 1200, 200),
    "Class 4": (34, 300, 1200, 250),
    "Class 5": (34, 350, 1200, 250),
    "Class 6": (30, 400, 1500, 300),
    "Class 7": (28, 400, 1500, 300),
    "Class 8": (26, 450, 1800, 350),
    "Class 9": (30, 500, 2000, 400),
    "Class 10": (26, 550, 2000, 400),
}
DEPT_SPLIT_9_10 = {"Science": 0.6, "Arts": 0.4}  # share of class strength


def school_days():
    days = []
    d = START
    while d <= END:
        if d.weekday() != 4 and d not in HOLIDAYS:  # Friday off (weekday 4)
            days.append(d)
        d += timedelta(days=1)
    return days


class Command(BaseCommand):
    help = "Wipe + seed 4 months of realistic demo data (up to 2026-10-13)."

    def handle(self, *args, **options):
        rng = random.Random(42)
        from academics.models import Section, Department, Unit
        from attendance.models import StaffAttendance, StudentAttendance
        from core.models import SystemConfig
        from finance.frontend_views import post_fee_collection, post_salary_payment
        from finance.models import FeeItem, LedgerHead, LedgerTransaction, Payment, SalaryRecord
        from staff.models import Employee, Leave, Teacher
        from students.models import Guardian, Student, StudentFee

        with transaction.atomic():
            self._wipe()
            config, _ = SystemConfig.objects.update_or_create(
                pk=1, defaults={"platform_name": "Ma Haad School & College"}
            )
            units = {u.label: u for u in Unit.objects.filter(label__in=list(CLASSES))}
            missing = set(CLASSES) - set(units)
            if missing:
                self.stdout.write(self.style.ERROR(f"Missing classes: {missing}. Run seed_school first."))
                return

            teachers = self._seed_staff(rng)
            students = self._seed_students(rng, units)
            months = [(2026, 6), (2026, 7), (2026, 8), (2026, 9), (2026, 10)]
            self._seed_fee_catalog(units, months)
            n_pay = self._seed_payments(rng, students, months, post_fee_collection)
            n_att = self._seed_attendance(rng, students, teachers)
            n_sal = self._seed_salaries(teachers, months, post_salary_payment)
            n_man = self._seed_manual_ledger(rng)

        self.stdout.write(self.style.SUCCESS(
            f"Ma Haad School & College seeded to 2026-10-13:\n"
            f"{len(teachers)} staff, {len(students)} students, "
            f"{n_pay} receipts, {n_att} attendance rows, "
            f"{n_sal} salary sheets, {n_man} manual ledger entries."
        ))

    # ----- wipe -----
    def _wipe(self):
        from attendance.models import StaffAttendance, StudentAttendance
        from finance.models import LedgerTransaction, Payment, SalaryRecord
        from staff.models import Employee, Leave, Teacher, TeacherSubject
        from students.models import Guardian, Student, StudentFee, StudentSubject
        StudentAttendance.objects.all().delete()
        StaffAttendance.objects.all().delete()
        Payment.objects.all().delete()
        SalaryRecord.objects.all().delete()
        LedgerTransaction.objects.all().delete()
        StudentFee.objects.all().delete()
        StudentSubject.objects.all().delete()
        Guardian.objects.all().delete()
        Leave.objects.all().delete()
        TeacherSubject.objects.all().delete()
        Student.objects.all().delete()
        Employee.objects.all().delete()
        Teacher.objects.all().delete()

    # ----- staff -----
    def _seed_staff(self, rng):
        from staff.models import Employee, Teacher
        teachers = []
        for i, (name, desig, kind, basic, allow) in enumerate(TEACHERS):
            t = Teacher.objects.create(
                name=name, phone=f"017{10000000 + i * 137913 % 89999999}",
                designation=desig, kind=kind, status="active",
                joining_date=date(2022 + (i % 4), (i % 12) + 1, 5),
                basic_salary=basic, extra_allowance=allow,
            )
            Employee.objects.create(
                name=name, phone=t.phone, role="staff" if kind == "staff" else "admin",
                joining_date=t.joining_date, basic_salary=basic,
                type="staff" if kind == "staff" else "teacher", teacher=t if kind == "teacher" else None,
            )
            teachers.append(t)
        return teachers

    # ----- students -----
    def _seed_students(self, rng, units):
        from academics.models import Department, Section
        from students.models import Guardian, Student, StudentFee
        boys = BOYS[:]
        girls = GIRLS[:]
        rng.shuffle(boys)
        rng.shuffle(girls)
        bi = gi = 0
        students = []
        for label, (count, monthly, admission, exam) in CLASSES.items():
            unit = units[label]
            # Default section A for everyone (admit rule).
            section_a, _ = Section.objects.get_or_create(unit=unit, label="A")
            depts = {}
            if label in ("Class 9", "Class 10"):
                for d in Department.objects.filter(unit=unit):
                    depts[d.label] = d
            sci_n = int(count * DEPT_SPLIT_9_10["Science"]) if depts else 0
            for roll in range(1, count + 1):
                if (roll + len(students)) % 2 == 0 and bi < len(boys):
                    name, gender = boys[bi], "male"
                    bi += 1
                elif gi < len(girls):
                    name, gender = girls[gi], "female"
                    gi += 1
                else:
                    name, gender = boys[bi % len(boys)], "male"
                    bi += 1
                dept = None
                if depts:
                    dept = depts.get("Science") if roll <= sci_n else depts.get("Arts")
                total = admission + monthly * 5 + exam * 2  # Jun-Oct + 2 term exams
                s = Student.objects.create(
                    name=name.strip(), gender=gender, status="active",
                    roll=roll, unit=unit, section=section_a, department=dept,
                    extra={
                        "schemaVersion": 1,
                        "previousInstitute": {
                            "name": "Ma Haad School & College",
                            "address": "",
                        },
                        "academicRecords": [],
                        "documents": [],
                    },
                    admission_date=date(2026, 1, 10) if roll % 5 else date(2026, 6, 12),
                    total_amount=total,
                )
                Guardian.objects.create(
                    student=s, name=f"{name.strip().split()[0]}'s Father",
                    phone=f"019{10000000 + (len(students) * 104729) % 89999999}",
                )
                StudentFee.objects.create(student=s, fee_type="Admission Fee", fee_name="Admission Fee", amount=admission, source="admission")
                for m in (6, 7, 8, 9, 10):
                    StudentFee.objects.create(
                        student=s, fee_type="Monthly Tuition", fee_name="Monthly Tuition",
                        amount=monthly, due_for=date(2026, m, 1), source="cycle",
                    )
                for m in (7, 9):
                    StudentFee.objects.create(
                        student=s, fee_type="Exam Fee", fee_name="Half-Yearly Exam" if m == 7 else "Test Exam",
                        amount=exam, due_for=date(2026, m, 1), source="cycle",
                    )
                students.append((s, monthly, admission, exam))
        return students

    def _seed_fee_catalog(self, units, months):
        from finance.models import FeeItem
        for label, (count, monthly, admission, exam) in CLASSES.items():
            unit = units[label]
            FeeItem.objects.get_or_create(unit=unit, department=None, name="Monthly Tuition", defaults={"amount": monthly, "cycle_days": 30})
            FeeItem.objects.get_or_create(unit=unit, department=None, name="Admission Fee", defaults={"amount": admission, "cycle_days": 0})
            FeeItem.objects.get_or_create(unit=unit, department=None, name="Exam Fee", defaults={"amount": exam, "cycle_days": 0})

    # ----- payments (fee collection) -----
    def _seed_payments(self, rng, students, months, post):
        from finance.models import Payment
        seq = 0
        n = 0
        for s, monthly, admission, exam in students:
            # admission paid at/near admission (older students: June)
            seq += 1
            adm_paid = admission if rng.random() < 0.9 else round(admission * 0.6)
            p = Payment.objects.create(
                student=s, fee_type="Admission Fee", amount=admission,
                discount=0, paid=adm_paid, due=admission - adm_paid,
                status="paid" if adm_paid >= admission else "partial",
                payment_date=date(2026, 6, rng.randint(15, 28)),
                receipt_number=f"R26-{seq:05d}", payment_months=[],
                breakdown=[{"feeType": "Admission Fee", "amount": float(admission), "paid": float(adm_paid)}],
            )
            post(p)
            n += 1
            for (y, m) in months:
                if rng.random() < 0.06:
                    continue  # unpaid month -> stays due
                day = rng.randint(1, 26)
                if date(y, m, 1) < START:
                    continue
                if y == 2026 and m == 10 and day > 13:
                    day = rng.randint(1, 13)  # up to yesterday only
                seq += 1
                full = rng.random() < 0.88
                paid = monthly if full else round(monthly * rng.choice([0.5, 0.6, 0.75]))
                p = Payment.objects.create(
                    student=s, fee_type="Monthly Tuition", amount=monthly,
                    discount=0, paid=paid, due=monthly - paid,
                    status="paid" if full else "partial",
                    payment_date=date(y, m, min(day, 28)),
                    receipt_number=f"R26-{seq:05d}", payment_months=[f"{y}-{m:02d}"],
                    breakdown=[{"feeType": "Monthly Tuition", "amount": float(monthly), "paid": float(paid)}],
                )
                post(p)
                n += 1
            for m, ename in ((7, "Half-Yearly Exam"), (9, "Test Exam")):
                if rng.random() < 0.82:
                    seq += 1
                    p = Payment.objects.create(
                        student=s, fee_type="Exam Fee", amount=exam,
                        discount=0, paid=exam, due=0, status="paid",
                        payment_date=date(2026, m, rng.randint(3, 20)),
                        receipt_number=f"R26-{seq:05d}", payment_months=[],
                        breakdown=[{"feeType": ename, "amount": float(exam), "paid": float(exam)}],
                    )
                    post(p)
                    n += 1
            s.recalculate_fees()
        return n

    # ----- attendance -----
    def _seed_attendance(self, rng, students, teachers):
        from attendance.models import StaffAttendance, StudentAttendance
        days = school_days()
        bulk = []
        for s, monthly, admission, exam in students:
            for d in days:
                r = rng.random()
                if r < 0.88:
                    st, ein, eout = "present", time(7, rng.randint(30, 59)), time(rng.choice([12, 13]), rng.randint(0, 59))
                elif r < 0.93:
                    st, ein, eout = "late", time(8, rng.randint(5, 40)), time(13, rng.randint(0, 30))
                elif r < 0.97:
                    st, ein, eout = "absent", None, None
                elif r < 0.99:
                    st, ein, eout = "leave", None, None
                else:
                    st, ein, eout = "holiday", None, None
                bulk.append(StudentAttendance(
                    student=s, unit=s.unit, section=None, date=d, status=st,
                    entry_time=ein, exit_time=eout,
                ))
                if len(bulk) >= 2000:
                    StudentAttendance.objects.bulk_create(bulk, ignore_conflicts=True)
                    bulk = []
        if bulk:
            StudentAttendance.objects.bulk_create(bulk, ignore_conflicts=True)
        n = StudentAttendance.objects.count()
        bulk = []
        for t in teachers:
            sid = t.public_id or f"tch_{t.pk}"
            for d in days:
                r = rng.random()
                st = "present" if r < 0.94 else ("late" if r < 0.97 else "absent")
                bulk.append(StaffAttendance(
                    staff_id=sid, staff_type="staff" if t.kind == "staff" else "teacher",
                    teacher=t if t.kind == "teacher" else None,
                    date=d, status=st,
                    entry_time=time(7, rng.randint(20, 59)) if st != "absent" else None,
                    exit_time=time(15, rng.randint(0, 30)) if st != "absent" else None,
                ))
        StaffAttendance.objects.bulk_create(bulk, ignore_conflicts=True)
        return n + StaffAttendance.objects.count()

    # ----- salaries -----
    def _seed_salaries(self, teachers, months, post):
        from finance.models import SalaryRecord
        from staff.models import Employee
        emps = {e.teacher_id: e for e in Employee.objects.filter(teacher__in=[t.pk for t in teachers])}
        n = 0
        for t in teachers:
            emp = emps.get(t.pk)
            if not emp:
                continue
            basic = float(t.basic_salary)
            allow = float(t.extra_allowance)
            for (y, m) in months:
                if y == 2026 and m == 10:
                    SalaryRecord.objects.create(
                        employee=emp, teacher=t, month=m, year=y,
                        basic=basic, allowance=allow, deduction=0, bonus=0,
                        status="pending", attendance_days=26, present_days=0,
                    )
                    n += 1
                    continue
                pay_day = date(y, m + 1, 5) if m < 12 else date(y + 1, 1, 5)
                if pay_day > END:
                    SalaryRecord.objects.create(
                        employee=emp, teacher=t, month=m, year=y,
                        basic=basic, allowance=allow, deduction=0, bonus=0,
                        status="pending", attendance_days=26, present_days=24,
                    )
                    n += 1
                    continue
                rec = SalaryRecord.objects.create(
                    employee=emp, teacher=t, month=m, year=y,
                    basic=basic, allowance=allow, deduction=0, bonus=1000 if m == 9 else 0,
                    status="paid", attendance_days=26, present_days=25,
                    payment_date=pay_day,
                )
                post(rec)
                n += 1
        return n

    # ----- manual ledger (all categories, realistic) -----
    def _seed_manual_ledger(self, rng):
        from finance.models import LedgerHead, LedgerTransaction
        LedgerHead.objects.get_or_create(name="Opening Balance", defaults={"kind": "income"})
        LedgerTransaction.objects.create(
            date=OPENING_DAY, kind="income", head="Opening Balance",
            amount=500000, ref_type="manual", note="Cash in hand + bank at system start",
        )
        entries = [
            # income
            (date(2026, 6, 20), "income", "Donation", 25000, "Local donor — library fund"),
            (date(2026, 7, 8), "income", "Canteen", 8000, "Canteen rent July"),
            (date(2026, 7, 18), "income", "Donation", 15000, "Guardian contribution"),
            (date(2026, 8, 6), "income", "Canteen", 8000, "Canteen rent August"),
            (date(2026, 8, 22), "income", "Rent Received", 12000, "Hall rent — wedding"),
            (date(2026, 9, 5), "income", "Canteen", 8500, "Canteen rent September"),
            (date(2026, 9, 12), "income", "Donation", 30000, "Annual function sponsor"),
            (date(2026, 10, 4), "income", "Canteen", 8500, "Canteen rent October"),
            (date(2026, 10, 9), "income", "Other Income", 5200, "Old furniture sale"),
            # expense
            (date(2026, 6, 18), "expense", "House Rent", 15000, "Building rent June"),
            (date(2026, 6, 25), "expense", "Stationery", 6800, "Exam paper + khata"),
            (date(2026, 7, 3), "expense", "Electricity", 5200, "June bill"),
            (date(2026, 7, 17), "expense", "House Rent", 15000, "Building rent July"),
            (date(2026, 7, 24), "expense", "Maintenance", 9400, "Fan + bench repair"),
            (date(2026, 8, 4), "expense", "Electricity", 6100, "July bill"),
            (date(2026, 8, 14), "expense", "House Rent", 15000, "Building rent August"),
            (date(2026, 8, 20), "expense", "Events", 25000, "Annual sports day"),
            (date(2026, 8, 27), "expense", "Stationery", 4300, "Chalk, register, ink"),
            (date(2026, 9, 3), "expense", "Electricity", 5800, "August bill"),
            (date(2026, 9, 10), "expense", "House Rent", 15000, "Building rent September"),
            (date(2026, 9, 16), "expense", "Transport", 7200, "Picnic bus advance"),
            (date(2026, 9, 25), "expense", "Maintenance", 5600, "Toilet + tube-well repair"),
            (date(2026, 10, 3), "expense", "Electricity", 4900, "September bill"),
            (date(2026, 10, 7), "expense", "House Rent", 15000, "Building rent October"),
            (date(2026, 10, 11), "expense", "Stationery", 3100, "Test exam paper"),
        ]
        for d, kind, head, amount, note in entries:
            LedgerHead.objects.get_or_create(name=head, defaults={"kind": kind})
            LedgerTransaction.objects.create(
                date=d, kind=kind, head=head, amount=amount,
                ref_type="manual", note=note,
            )
        return len(entries) + 1
