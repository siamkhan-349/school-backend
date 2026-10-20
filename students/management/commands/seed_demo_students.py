"""Seed demo students exactly the way /admin/students/new admits them.

Distributes COUNT students across every class (and every department where
the class has them), fills every admit-form field except the optional Card
ID, backdates admission 2-3 months, accrues monthly dues on the 1st via the
real cycle job, then records realistic payments (full / partial / unpaid).

Usage:
    python manage.py seed_demo_students --count 200
"""

import datetime
import random
from decimal import Decimal

from django.core.management.base import BaseCommand

MALE_FIRST = [
    "Rakibul", "Tanvir", "Mehedi", "Ariful", "Sakib", "Naim", "Fahim", "Rifat",
    "Tamim", "Hasan", "Mahmud", "Rahad", "Siam", "Tanjid", "Farhan", "Ibrahim",
    "Yasin", "Sabbir", "Jahid", "Ratul", "Nabil", "Asif", "Rafi", "Akash",
    "Hridoy", "Shanto", "Omar", "Rayhan", "Sifat", "Munna", "Rony", "Shuvo",
    "Tuhin", "Emon", "Anik", "Bijoy", "Joy", "Hamza", "Fahad", "Nahid",
]
FEMALE_FIRST = [
    "Fatima", "Ayesha", "Nusrat", "Mim", "Priya", "Sadia", "Tania", "Riya",
    "Sumaiya", "Mariam", "Jannat", "Sanjida", "Tasnim", "Nabila", "Raisa",
    "Ishrat", "Laboni", "Shanta", "Mou", "Tumpa", "Keya", "Dipa", "Ruma",
    "Shila", "Moni", "Rina", "Shirin", "Kulsum", "Hafsa", "Maryam", "Surovi",
    "Anika", "Tanisha", "Protiva", "Oishi", "Suborna", "Afrin", "Lima", "Popy",
]
LAST = [
    "Islam", "Ahmed", "Rahman", "Hossain", "Uddin", "Khan", "Chowdhury",
    "Mia", "Sarker", "Akter", "Begum", "Khatun", "Hasan", "Ali", "Haque",
    "Faruk", "Mahmud", "Das", "Ghosh", "Talukder",
]
GUARDIAN_FIRST = [
    "Abdul", "Mohammad", "Abul", "Fazlul", "Nazrul", "Harun", "Karim",
    "Rahim", "Salim", "Jalal", "Kamal", "Jamal", "Anwar", "Delwar",
    "Mokbul", "Aynal", "Chan", "Dulal", "Kafil", "Rustam",
]
AREAS = [
    "Dhanmondi, Dhaka", "Mirpur-10, Dhaka", "Uttara, Dhaka", "Jatrabari, Dhaka",
    "Narayanganj", "Cumilla", "Chattogram", "Savar, Dhaka", "Gazipur",
    "Mymensingh", "Sylhet", "Rajshahi", "Barishal", "Rangpur", "Bogura",
]
SCHOOLS = [
    "Purba Para Govt Primary School", "Model Academy", "Ideal School",
    "Greenfield International", "Adarsha Bidyalaya", "New Horizon School", "",
]
COLLECTORS = ["Admin", "Karim Sir", "Nasrin Madam"]


class Command(BaseCommand):
    help = "Seed demo students through the real admit path + realistic payments."

    def add_arguments(self, parser):
        parser.add_argument("--count", type=int, default=200)
        parser.add_argument("--seed", type=int, default=20261012)

    def handle(self, *args, **options):
        import datetime as dt

        from accounts.models import User
        from academics.models import Section, Department, Subject, Unit
        from finance.cycle import catalog_for_student, generate_cycle_dues
        from finance.frontend_views import (
            compute_payment,
            next_receipt_number,
            resolve_payment_method,
        )
        from finance.models import FeeItem, Payment
        from students.frontend_views import StudentFrontSerializer, StudentViewSet
        from students.models import Student, StudentFee

        rng = random.Random(options["seed"])
        count = options["count"]
        today = dt.date.today()

        units = sorted(
            Unit.objects.all(), key=lambda u: [int(p) if p.isdigit() else p for p in u.label.split()]
        )
        if not units:
            self.stderr.write("No classes found.")
            return

        # ---- plan: per-class quotas, dept split where present ----
        plan = []
        per_class, extra = divmod(count, len(units))
        for i, unit in enumerate(units):
            n = per_class + (1 if i < extra else 0)
            depts = list(
                Department.objects.filter(unit=unit).order_by("label")
            ) if unit.has_departments else []
            if depts:
                for j in range(n):
                    plan.append((unit, depts[j % len(depts)]))
            else:
                plan.extend([(unit, None)] * n)
        rng.shuffle(plan)

        # ---- section + roll counters (roll unique per unit+section) ----
        def section_for(unit, idx):
            label = ["A", "B"][idx % 2]
            section, _ = Section.objects.get_or_create(unit=unit, label=label)
            return section

        next_roll = {}
        for unit in units:
            for section in Section.objects.filter(unit=unit):
                top = (
                    Student.objects.filter(unit=unit, section=section)
                    .order_by("-roll")
                    .first()
                )
                next_roll[(unit.id, section.id)] = (top.roll or 0) + 1 if top and top.roll else 1

        used_phones = set(
            Student.objects.exclude(phone="").values_list("phone", flat=True)
        )
        used_gphones = set(
            s for s in
            list(Student.objects.exclude(phone="").values_list("phone", flat=True))
        )

        def fresh_phone(used):
            while True:
                p = f"013{rng.randint(10000000, 99999999)}"
                if p not in used:
                    used.add(p)
                    return p

        created_ids = []
        for idx, (unit, dept) in enumerate(plan):
            male = rng.random() < 0.5
            first = rng.choice(MALE_FIRST if male else FEMALE_FIRST)
            name = f"{first} {rng.choice(LAST)}"
            section = section_for(unit, idx // 2)
            key = (unit.id, section.id)
            roll = next_roll.get(key, 1)
            next_roll[key] = roll + 1

            try:
                class_no = int("".join(ch for ch in unit.label if ch.isdigit()) or 5)
            except ValueError:
                class_no = 5
            age = class_no + 5 + rng.choice([-1, 0, 0, 1])
            dob = today - dt.timedelta(days=age * 365 + rng.randint(0, 300))

            days_ago = rng.randint(60, 95)
            admit_day = today - dt.timedelta(days=days_ago)

            if dept is not None:
                subs = Subject.objects.filter(unit=unit, department__isnull=True)
                subs = list(subs) + list(Subject.objects.filter(unit=unit, department=dept))
            else:
                subs = list(Subject.objects.filter(unit=unit))
            subject_labels = [s.label for s in subs]

            catalog = catalog_for_student(unit, dept, section)
            fee_dues = [
                {
                    "name": item.name,
                    "amount": float(item.amount or 0),
                    "dueFor": "",
                    "feeItemId": item.public_id or "",
                    "source": "admission",
                }
                for item in catalog
                if float(item.amount or 0) > 0
            ]
            fee_map = {d["name"]: d["amount"] for d in fee_dues}
            total = round(sum(fee_map.values()), 2)

            payload = {
                "name": name,
                "gender": "male" if male else "female",
                "roll": str(roll),
                "guardianName": f"{rng.choice(GUARDIAN_FIRST)} {rng.choice(LAST)}",
                "guardianPhone": fresh_phone(used_gphones),
                "guardianPhone2": fresh_phone(used_gphones) if rng.random() < 0.3 else "",
                "dateOfBirth": dob.isoformat(),
                "phone": fresh_phone(used_phones) if rng.random() < 0.4 else "",
                "instituteName": rng.choice(SCHOOLS),
                "address": f"House {rng.randint(1, 80)}, {rng.choice(AREAS)}",
                "unitId": unit.public_id,
                "batchId": section.public_id,
                "departmentId": dept.public_id if dept else "",
                "subjects": subject_labels,
                "feeBreakdown": fee_map,
                "feeDues": fee_dues,
                "totalAmount": total,
                "paidAmount": 0,
                "status": "active",
            }
            ser = StudentFrontSerializer(data=payload)
            if not ser.is_valid():
                self.stderr.write(f"skip {name}: {ser.errors}")
                continue
            obj = ser.save()
            StudentViewSet._apply_fee_totals(obj, payload)
            # Backdate admission; pin the admission-month cycle row so the
            # monthly job accrues the following 1sts (not 30d from today).
            obj.admission_date = admit_day
            obj.save(update_fields=["admission_date"])
            StudentFee.objects.filter(
                student=obj, fee_item__cycle_days=30
            ).update(due_for=dt.date(admit_day.year, admit_day.month, 1))
            created_ids.append(obj.pk)

        self.stdout.write(f"Admitted {len(created_ids)} students.")

        # ---- accrue monthly dues on the 1st (real job) ----
        result = generate_cycle_dues(as_of=today)
        self.stdout.write(
            f"Cycle dues: {result['created']} new dues for {result['students']} students."
        )

        # ---- realistic payments: ~40% full, ~35% partial, ~25% unpaid ----
        full = partial = unpaid = 0
        students = list(
            Student.objects.filter(pk__in=created_ids)
            .select_related("unit")
            .prefetch_related("fee_breakdown")
            .order_by("pk")
        )
        for s in students:
            dice = rng.random()
            rows = list(s.fee_breakdown.order_by("due_for", "id"))
            if not rows or dice >= 0.75:
                unpaid += 1
                continue
            method = resolve_payment_method(rng.choice(["cash", "cash", "cash", "bkash", "nagad"]))
            collector = rng.choice(COLLECTORS)

            def pay(lines, pay_date, note=""):
                amount = round(sum(float(l[1]) for l in lines), 2)
                paid = round(sum(float(l[2]) for l in lines), 2)
                if paid <= 0:
                    return
                breakdown = [
                    {"feeType": name, "amount": amt, "paid": pd, **({"dueFor": df} if df else {})}
                    for name, amt, pd, df in lines
                ]
                computed = compute_payment(amount, 0, paid, pay_date)
                Payment.objects.create(
                    student=s,
                    fee_type=breakdown[0]["feeType"],
                    amount=amount,
                    discount=0,
                    paid=paid,
                    due=computed["due"],
                    status=computed["status"],
                    payment_method=method,
                    payment_date=pay_date,
                    payment_months=[],
                    breakdown=breakdown,
                    collector_name=collector,
                    receipt_number=next_receipt_number(pay_date),
                    notes=note,
                )

            if dice < 0.40:
                # Full: admission receipt at admit week, then one receipt
                # per cycle month a few days after the 1st.
                adm = [r for r in rows if r.source == "admission"]
                cyc = [r for r in rows if r.source != "admission"]
                if adm:
                    d = min(s.admission_date + dt.timedelta(days=rng.randint(0, 7)), today)
                    pay(
                        [(r.display_name, float(r.amount), float(r.amount),
                          r.due_for.isoformat() if r.due_for else "") for r in adm],
                        d.isoformat(),
                    )
                by_month = {}
                for r in cyc:
                    by_month.setdefault(r.due_for, []).append(r)
                for due_for, group in sorted(by_month.items(), key=lambda kv: kv[0] or dt.date.min):
                    base = due_for or today
                    d = min(base + dt.timedelta(days=rng.randint(1, 10)), today)
                    pay(
                        [(r.display_name, float(r.amount), float(r.amount),
                          r.due_for.isoformat() if r.due_for else "") for r in group],
                        d.isoformat(),
                        "Monthly beton" if rng.random() < 0.2 else "",
                    )
                full += 1
            else:
                # Partial: admission fully paid, cycle months left hanging —
                # sometimes half of one head.
                adm = [r for r in rows if r.source == "admission"]
                cyc = [r for r in rows if r.source != "admission"]
                if adm:
                    d = min(s.admission_date + dt.timedelta(days=rng.randint(0, 10)), today)
                    pay(
                        [(r.display_name, float(r.amount), float(r.amount),
                          r.due_for.isoformat() if r.due_for else "") for r in adm],
                        d.isoformat(),
                    )
                if cyc and rng.random() < 0.6:
                    first = cyc[0]
                    amt = float(first.amount)
                    pd = amt if rng.random() < 0.5 else round(amt / 2, 2)
                    base = first.due_for or today
                    d = min(base + dt.timedelta(days=rng.randint(1, 12)), today)
                    pay(
                        [(first.display_name, amt, pd,
                          first.due_for.isoformat() if first.due_for else "")],
                        d.isoformat(),
                    )
                partial += 1

        self.stdout.write(
            f"Payments — full: {full}, partial: {partial}, unpaid: {unpaid}."
        )

        # The demo guardian opens the parent portal on a real child: link the
        # first seeded student unless the account already carries a link
        # (hand-edited links must survive a re-seed).
        if created_ids:
            guardian = User.objects.filter(username="parent").first()
            first_child = Student.objects.filter(pk__in=created_ids).order_by("pk").first()
            if (
                guardian is not None
                and first_child is not None
                and not (guardian.children_refs or [])
            ):
                guardian.children_refs = [{"id": str(first_child.pk)}]
                guardian.save(update_fields=["children_refs"])
                self.stdout.write(f"Linked parent login to {first_child.name}.")

        _ = (Decimal, FeeItem)
