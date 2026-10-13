import json
import os
from datetime import datetime, time as dtime
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils.dateparse import parse_date, parse_datetime

from accounts.models import User
from academics.models import Batch, Unit, Routine, Subject
from attendance.models import StaffAttendance, StudentAttendance
from core.models import (
    FilterOption,
    Module,
    PaymentMethod,
    Subscription,
    SystemConfig,
)
from events.models import Event
from exams.models import (
    Exam,
    ExamTemplate,
    ExamTemplateSubject,
    ResultEntry,
)
from finance.models import Payment, SalaryRecord
from sms.models import SmsBalance as SmsBalanceSms, SmsMessage, SmsTemplate
from staff.models import Employee, Leave, Teacher
from students.models import Guardian, Student, StudentSubject

BATCH_SIZE = 2000


def batch_resolver(public_id_by_pair):
    """Maps a mock ``(unitId, batchId)`` pair to the seeded ``Batch`` row.

    Batches are seeded per class/unit, so ``public_id_by_pair`` is built while
    seeding them. The bare ``batchId`` fallback keeps fixtures that only
    reference a single class working.
    """

    by_public = {b.public_id: b for b in Batch.objects.all()}

    def resolve(unit_id, batch_id):
        if not batch_id:
            return None
        return by_public.get(public_id_by_pair.get((unit_id, batch_id))) or by_public.get(
            batch_id
        )

    return resolve

DAY_MAP = {
    "saturday": "Sat",
    "sunday": "Sun",
    "monday": "Mon",
    "tuesday": "Tue",
    "wednesday": "Wed",
    "thursday": "Thu",
    "friday": "Fri",
}

MODULE_STATUS_MAP = {
    "available": Module.Status.ACTIVE,
    "deprecated": Module.Status.INACTIVE,
    "coming_soon": Module.Status.INACTIVE,
    "active": Module.Status.ACTIVE,
    "inactive": Module.Status.INACTIVE,
}


def to_date(value):
    if not value:
        return None
    return parse_date(str(value)) or None


def to_dt(value):
    from django.utils import timezone

    if not value:
        return None
    parsed = parse_datetime(str(value))
    if parsed:
        return timezone.make_aware(parsed) if timezone.is_naive(parsed) else parsed
    d = parse_date(str(value))
    if d:
        return timezone.make_aware(datetime.combine(d, datetime.min.time()))
    return None


def num(value):
    try:
        return Decimal(str(value))
    except (TypeError, ValueError):
        return Decimal("0")


def to_int(value):
    """A whole number from a mock value, or ``None`` when it is not one.

    ``None`` rather than zero, so a caller can tell "the mock did not name
    anything" from "the mock named zero" and leave the field alone in the first
    case.
    """

    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def to_time(value):
    if not value:
        return None
    parts = str(value).split(":")
    try:
        hours = int(parts[0])
        minutes = int(parts[1]) if len(parts) > 1 else 0
        return dtime(hours, minutes)
    except (IndexError, ValueError):
        return None


def chunked(items, size=BATCH_SIZE):
    for i in range(0, len(items), size):
        yield items[i : i + size]


class Command(BaseCommand):
    help = "Seed the database from cms_frontend/src/lib/mockData JSON files."

    def add_arguments(self, parser):
        parser.add_argument(
            "--path",
            dest="path",
            default=None,
            help="Path to the mockData directory.",
        )
        parser.add_argument(
            "--no-clear",
            action="store_false",
            dest="clear",
            default=True,
            help="Do not delete existing records before seeding.",
        )
        parser.add_argument(
            "--yes",
            action="store_true",
            dest="force",
            default=False,
            help=(
                "Required to seed a database whose name is not a test database. "
                "Seeding deletes every table it touches, so the guard is on by "
                "default and this flag is how you say you meant it."
            ),
        )

    def guard_target_database(self, options):
        """Refuse to seed a real database unless the operator insists.

        This command deletes before it creates — fifteen ``.all().delete()``
        calls across students, results, payments, templates and messages. Run
        against a development database it does not ask first, it succeeds
        quietly and the previous contents are simply gone, with no undo and no
        prompt. That is not a hazard worth leaving to carelessness, because the
        cost is somebody's work rather than a failed command.

        The check is on the *resolved* database name, not on how the command was
        invoked, so a settings override cannot smuggle past it. Note that
        ``DATABASES['default']['TEST']['NAME']`` is deliberately not consulted:
        it governs ``manage.py test`` and nothing else, so believing it protects
        a management command is exactly the mistake this guard exists to catch.
        """
        from django.db import connection

        name = connection.settings_dict.get("NAME") or "(unnamed)"
        looks_like_test = "test" in name.lower()
        if looks_like_test or options.get("force"):
            self.stdout.write(f"Seeding database: {name}")
            return

        counts = []
        for label, model in (("students", Student), ("exams", Exam), ("templates", ExamTemplate)):
            try:
                counts.append(f"{model.objects.count()} {label}")
            except Exception:
                # A table that is not migrated yet is a reason to stop, not a
                # reason to guess at a number.
                counts.append(f"? {label}")
        self.stderr.write(
            self.style.ERROR(
                f"Refusing to seed '{name}': it is not a test database and this "
                f"command deletes what is already there ({', '.join(counts)} at "
                f"least, plus attendance, payments, results and messages).\n"
                f"  Pass --yes if that is genuinely the database you want "
                f"replaced.\n"
                f"  To seed a throwaway copy instead, point DATABASES at a test "
                f"database before running this."
            )
        )
        raise SystemExit(1)

    def get_path(self, options):
        if options.get("path"):
            return options["path"]
        return str(
            settings.BASE_DIR.parent
            / "cms_frontend"
            / "src"
            / "lib"
            / "mockData"
        )

    def load(self, data_dir, name):
        with open(
            os.path.join(data_dir, name), encoding="utf-8"
        ) as fh:
            return json.load(fh)

    # The mock files name exams and templates by a string id ("omr_001",
    # "omt_001"); the rows are keyed by a number. These maps carry one to the
    # other, so a result can be attached to the exam the mock meant and an
    # exam can point at the template the mock meant.
    exam_ids_by_mock: dict = {}
    template_ids_by_mock: dict = {}

    def clear(self):
        self.stdout.write("Clearing existing seedable data...")
        self.batch_public_ids = {}
        for model in (
            ExamTemplateSubject,
            ExamTemplate,
            ResultEntry,
            Exam,
            Payment,
            SalaryRecord,
            Routine,
            StudentSubject,
            StudentAttendance,
            StaffAttendance,
            Student,
            Guardian,
            Leave,
            Employee,
            Teacher,
            Event,
            SmsMessage,
            SmsTemplate,
            SmsBalanceSms,
            FilterOption,
            Subject,
            Batch,
            Unit,
            Module,
            PaymentMethod,
            Subscription,
            SystemConfig,
        ):
            model.objects.all().delete()
        User.objects.exclude(is_superuser=True).delete()
        self.stdout.write("Cleared.")

    def seed_basic(self, data):
        config = data["system_config.json"]
        SystemConfig.objects.all().delete()
        SystemConfig.objects.create(
            platform_name=config.get("platformName", "Coaching Management"),
            support_email=config.get("supportEmail", ""),
            default_seat_limit=int(config.get("defaultSeatLimit", 0)),
            invite_only=bool(config.get("inviteOnly", False)),
            maintenance_mode=bool(config.get("maintenanceMode", False)),
            # Seeded explicitly rather than left to the field default so the
            # mock and the database cannot disagree about what a fresh install
            # does. A result that went out before anybody read it cannot be
            # taken back from a guardian's phone, so the mock says
            # "after_publish" — the mode that cannot be regretted. The template is
            # left empty here and filled in by `seed_sms`, which is the pass that
            # creates the templates it has to name.
            result_sms_mode=config.get("resultSmsMode", "after_publish"),
        )

        Module.objects.all().delete()
        for row in data["modules.json"]:
            Module.objects.create(
                key=row["key"],
                name=row.get("name", row["key"]),
                description=row.get("description", ""),
                category=row.get("category", "academic"),
                base_price=num(row.get("basePrice", 0)),
                discount_percent=num(row.get("discountPercent", 0)),
                is_mandatory=bool(row.get("isMandatory", False)),
                dependencies=row.get("dependencies", []),
                status=MODULE_STATUS_MAP.get(row.get("status", "available"), "active"),
            )

        Subscription.objects.all().delete()
        subs = data["subscriptions.json"]
        if isinstance(subs, dict):
            subs = subs.get("subscriptions", [])
        for row in subs:
            raw_modules = row.get("enabledModules", [])
            normalized = ["mcq" if k == "omr" else k for k in raw_modules]
            Subscription.objects.create(
                status=row.get("status", "active"),
                enabled_modules=normalized,
            )
        if not Subscription.objects.exists():
            Subscription.objects.create(
                status=Subscription.Status.ACTIVE, enabled_modules=[]
            )

        PaymentMethod.objects.all().delete()
        pm = data["payment_methods.json"]
        methods = pm.get("methods", []) if isinstance(pm, dict) else pm
        for row in methods:
            PaymentMethod.objects.create(
                label=row.get("label", ""),
                type=row.get("type", "cash"),
                account_holder=row.get("accountHolder", ""),
                account_number=row.get("accountNumber", ""),
                instructions=row.get("instructions", ""),
                enabled=bool(row.get("enabled", True)),
                sort_order=int(row.get("sortOrder", 0)),
            )

    def seed_filter_options_and_units(self, data):
        filter_rows = data["filter_options.json"]
        if isinstance(filter_rows, dict):
            filter_rows = filter_rows.get("options", [])

        FilterOption.objects.all().delete()
        for row in filter_rows:
            if row.get("category") == "batch":
                continue
            FilterOption.objects.create(
                public_id=row.get("id", None),
                category=row.get("category", "other"),
                label=row.get("label", ""),
                value=row.get("value", ""),
                is_active=bool(row.get("isActive", True)),
            )

        class_rows = [r for r in filter_rows if r.get("category") == "class"]
        batch_rows = [r for r in filter_rows if r.get("category") == "batch"]

        Unit.objects.all().delete()
        Batch.objects.all().delete()

        unit_rows = []
        for row in class_rows:
            unit_rows.append(
                Unit(
                    label=row.get("label", row.get("value", "")),
                    public_id=row.get("value", ""),
                )
            )
        Unit.objects.bulk_create(unit_rows, ignore_conflicts=True)

        unit_by_public = {c.public_id: c for c in Unit.objects.all()}
        first_unit = next(iter(unit_by_public.values()), None)

        student_rows = data["students.json"]
        pairs = []
        seen_pairs = set()
        for row in student_rows:
            cls = row.get("unitId")
            batch = row.get("batchId")
            if not batch or not cls or (cls, batch) in seen_pairs:
                continue
            seen_pairs.add((cls, batch))
            pairs.append((cls, batch))
        if not pairs and first_unit:
            pairs = [
                (first_unit.public_id, row.get("value", ""))
                for row in batch_rows
            ]

        # Batches are seeded per class/unit, so their public ids are namespaced
        # as <fo_bat_xxx>_<unitId>. The fo_bat_ prefix is what the filter
        # options endpoint uses to route a row to academics.Batch.
        template_by_value = {}
        for row in batch_rows:
            value = row.get("value", "")
            raw_id = str(row.get("id") or "")
            prefix = raw_id if raw_id.startswith("fo_bat_") else f"fo_bat_{value}"
            template_by_value[value] = (prefix, row)

        batches = []
        public_id_by_pair = {}
        for cls_public, value in pairs:
            unit = unit_by_public.get(cls_public)
            if not unit:
                continue
            prefix, row = template_by_value.get(value, (f"fo_bat_{value}", {}))
            public_id = f"{prefix}_{cls_public}"
            public_id_by_pair[(cls_public, value)] = public_id
            batches.append(
                Batch(
                    public_id=public_id,
                    label=row.get("label", value),
                    unit=unit,
                    is_active=bool(row.get("isActive", True)),
                )
            )
        Batch.objects.bulk_create(batches, ignore_conflicts=True)
        self.batch_public_ids = public_id_by_pair

    def seed_subjects(self, data):
        Subject.objects.all().delete()
        unit_by_label = {}
        for cls in Unit.objects.all():
            unit_by_label.setdefault(cls.label, cls)

        rows = data["subject.json"]
        subjects = []
        for row in rows:
            unit_name = row.get("unitName", "")
            try:
                status_value = int(row.get("status", 1))
            except (TypeError, ValueError):
                status_value = 1
            if status_value not in {c.value for c in Subject.FeeType}:
                status_value = 1
            subjects.append(
                Subject(
                    public_id=row.get("id", None),
                    category=row.get("category", "subject"),
                    label=row.get("label", ""),
                    unit_name=unit_name,
                    unit=unit_by_label.get(unit_name),
                    amount=num(row.get("amount", 0)),
                    status=status_value,
                    is_active=bool(row.get("isActive", True)),
                )
            )
        Subject.objects.bulk_create(subjects, ignore_conflicts=True)

    def seed_teachers_employees(self, data):
        Teacher.objects.all().delete()
        Employee.objects.all().delete()

        teachers = []
        for row in data["teachers.json"]:
            teachers.append(
                Teacher(
                    public_id=row.get("id", None),
                    name=row.get("name", ""),
                    phone=row.get("phone", ""),
                    designation=row.get("designation", ""),
                    joining_date=to_date(row.get("joiningDate")),
                    salary_type=row.get("salaryType", "monthly"),
                    basic_salary=num(row.get("basicSalary", 0)),
                    status=row.get("status", "active"),
                )
            )
        Teacher.objects.bulk_create(teachers, ignore_conflicts=True)
        teacher_by_public = {t.public_id: t for t in Teacher.objects.all()}

        employees = []
        for row in data["employees.json"]:
            teacher = teacher_by_public.get(row.get("teacherId"))
            employees.append(
                Employee(
                    public_id=row.get("id", None),
                    name=row.get("name", ""),
                    phone=row.get("phone", ""),
                    address=row.get("address", ""),
                    role=row.get("role", "staff"),
                    joining_date=to_date(row.get("joiningDate")),
                    salary_type=row.get("salaryType", "monthly"),
                    basic_salary=num(row.get("basicSalary", 0)),
                    type=row.get("type", "staff"),
                    teacher=teacher,
                    status=row.get("status", "active"),
                )
            )
        Employee.objects.bulk_create(employees, ignore_conflicts=True)

    def seed_students(self, data):
        Student.objects.all().delete()
        Guardian.objects.all().delete()
        StudentSubject.objects.all().delete()

        unit_by_public = {c.public_id: c for c in Unit.objects.all()}
        resolve_batch = batch_resolver(self.batch_public_ids)

        # The fixture reuses roll numbers across a class/batch and repeats a
        # handful of names, which collides with unique_student_roll and makes
        # one person look like they sit in several batches. Renumber the rolls
        # per class/batch and suffix repeated names so every seeded student is
        # a distinct person with a distinct roll.
        roll_counters = {}
        roll_taken = {}
        name_counters = {}
        # The fixture names students by its own ids, and those ids are not the
        # ones the app uses any more. Remember the row against the student it
        # creates so every later pass can find that student again.
        students_by_mock = {}
        for row in data["students.json"]:
            unit = unit_by_public.get(row.get("unitId"))
            batch = resolve_batch(row.get("unitId"), row.get("batchId"))
            roll_key = (unit.id if unit else None, batch.id if batch else None)
            taken = roll_taken.setdefault(roll_key, set())
            # Exported fixtures carry the real rolls — keep them when they are
            # positive and still free in this class/batch, otherwise renumber
            # from the top as before (old fixtures name no roll at all).
            wanted = row.get("roll")
            try:
                wanted = int(str(wanted).strip()) if wanted is not None else None
            except (TypeError, ValueError):
                wanted = None
            if wanted and wanted > 0 and wanted not in taken:
                roll = wanted
            else:
                roll_counters[roll_key] = roll_counters.get(roll_key, 0) + 1
                roll = roll_counters[roll_key]
                while roll in taken:
                    roll_counters[roll_key] += 1
                    roll = roll_counters[roll_key]
            taken.add(roll)

            raw_name = row.get("name", "").strip()
            name_counters[raw_name] = name_counters.get(raw_name, 0) + 1
            name = raw_name
            if name_counters[raw_name] > 1:
                name = f"{raw_name} ({name_counters[raw_name]})"

            student = Student(
                name=name,
                gender=str(row.get("gender", "")).lower(),
                date_of_birth=to_date(row.get("dateOfBirth")),
                phone=row.get("phone", ""),
                address=row.get("address", ""),
                roll=roll,
                unit=unit,
                batch=batch,
                institute_name=row.get("instituteName", ""),
                admission_date=to_date(str(row.get("createdAt", "")).split("T")[0])
                if row.get("createdAt")
                else None,
                status=row.get("status", "active").lower(),
            )
            student.save()
            students_by_mock[row.get("id")] = student

        self.students_by_mock = students_by_mock

        guardians = []
        for row in data["students.json"]:
            student = students_by_mock.get(row.get("id"))
            if not student:
                continue
            guardians.append(
                Guardian(
                    student=student,
                    name=row.get("guardianName", ""),
                    phone=row.get("guardianPhone", ""),
                    phone2=row.get("guardianPhone2", ""),
                )
            )
        Guardian.objects.bulk_create(guardians, ignore_conflicts=True)

        subject_labels = {s.label: s for s in Subject.objects.all()}
        # The fixture charges one admission fee per unit and states it as
        # `totalAmount`; `subjects` is only ever what the student studies.
        fee_by_unit = {
            s.unit_id: s
            for s in Subject.objects.filter(
                status=Subject.FeeType.ADMISSION, unit_id__isnull=False
            )
        }

        ss_rows = []
        for row in data["students.json"]:
            student = students_by_mock.get(row.get("id"))
            if not student:
                continue
            # A subject is not a charge. Writing its catalogue price here was
            # how a 20,000 course became a 22,400 bill, so these go across at
            # nothing and the money is written once, on the fee.
            for label in (row.get("subjects") or {}):
                subject = subject_labels.get(label)
                if subject:
                    ss_rows.append(
                        StudentSubject(student=student, subject=subject, amount=0)
                    )
            fee = fee_by_unit.get(student.unit_id)
            if fee is not None:
                ss_rows.append(
                    StudentSubject(
                        student=student,
                        subject=fee,
                        amount=num(row.get("totalAmount", fee.amount or 0) or 0),
                    )
                )
        StudentSubject.objects.bulk_create(ss_rows, ignore_conflicts=True)

    def seed_leaves(self, data):
        Leave.objects.all().delete()
        teacher_by_public = {t.public_id: t for t in Teacher.objects.all()}
        leaves = []
        for row in data["leaves.json"]:
            teacher = teacher_by_public.get(row.get("teacherId"))
            if not teacher:
                continue
            leaves.append(
                Leave(
                    public_id=row.get("id", None),
                    teacher=teacher,
                    type=row.get("type", "leave"),
                    start_date=to_date(row.get("startDate")),
                    end_date=to_date(row.get("endDate")),
                    days=int(row.get("days", 0)),
                    reason=row.get("reason", ""),
                    status=row.get("status", "pending"),
                    salary_deductible=bool(row.get("salaryDeductible", False)),
                    note=row.get("note", ""),
                    resolved_at=to_dt(row.get("resolvedAt")) or None,
                )
            )
        Leave.objects.bulk_create(leaves, ignore_conflicts=True)

    def seed_routines(self, data):
        Routine.objects.all().delete()
        unit_by_public = {c.public_id: c for c in Unit.objects.all()}
        resolve_batch = batch_resolver(self.batch_public_ids)
        teacher_by_public = {t.public_id: t for t in Teacher.objects.all()}

        def get_subject(label, unit):
            subject = Subject.objects.filter(label=label).first()
            if not subject:
                subject = Subject.objects.create(
                    label=label,
                    category="subject",
                    unit_name=unit.label if unit else "",
                    unit=unit,
                )
            return subject

        rows = data["routines.json"]
        created = 0
        for chunk in chunked(rows):
            batch = []
            for row in chunk:
                unit = unit_by_public.get(row.get("unitId"))
                if not unit:
                    continue
                # A teacher is often assigned later, so a row without one is a
                # slot waiting for a teacher, not a reason to drop the row.
                teacher = teacher_by_public.get(row.get("teacherId"))
                start = to_time(row.get("startTime"))
                if not start:
                    continue
                batch.append(
                    Routine(
                        public_id=row.get("id", None),
                        unit=unit,
                        batch=resolve_batch(row.get("unitId"), row.get("batchId")),
                        subject=get_subject(row.get("subject", ""), unit),
                        extra_subjects=[s for s in (row.get("extraSubjects") or []) if s],
                        teacher=teacher,
                        extra_teachers=[t for t in (row.get("extraTeachers") or []) if t],
                        room=row.get("room", ""),
                        title=row.get("title", ""),
                        day=DAY_MAP.get(str(row.get("day", "")).lower(), "Sat"),
                        start_time=start,
                        end_time=to_time(row.get("endTime")),
                        status=row.get("status", "active"),
                        routine_type=row.get("routineType", "class"),
                    )
                )
            created += len(batch)
            Routine.objects.bulk_create(batch, ignore_conflicts=True)
        self.stdout.write(f"  routines: {created} rows attempted")

    def seed_attendance(self, data):
        StudentAttendance.objects.all().delete()
        StaffAttendance.objects.all().delete()

        students_by_mock = self.students_by_mock
        unit_by_public = {c.public_id: c for c in Unit.objects.all()}
        resolve_batch = batch_resolver(self.batch_public_ids)

        rows = data["attendance.json"]
        created = 0
        for chunk in chunked(rows):
            batch = []
            for row in chunk:
                student = students_by_mock.get(row.get("studentId"))
                if not student:
                    continue
                batch.append(
                    StudentAttendance(
                        public_id=row.get("id", None),
                        student=student,
                        unit=unit_by_public.get(row.get("unitId"))
                        or student.unit,
                        batch=resolve_batch(
                            row.get("unitId") or student.unit.public_id,
                            row.get("batchId"),
                        )
                        or student.batch,
                        date=to_date(row.get("date")),
                        status=row.get("status", "present"),
                    )
                )
            created += len(batch)
            StudentAttendance.objects.bulk_create(batch, ignore_conflicts=True)
        self.stdout.write(f"  student attendance: {created} rows attempted")

        teacher_by_public = {t.public_id: t for t in Teacher.objects.all()}
        employee_by_public = {e.public_id: e for e in Employee.objects.all()}

        rows = data["staffAttendance.json"]
        created = 0
        for chunk in chunked(rows):
            batch = []
            for row in chunk:
                staff_type = row.get("staffType", "teacher")
                batch.append(
                    StaffAttendance(
                        staff_id=row.get("staffId", ""),
                        staff_type=staff_type,
                        teacher=teacher_by_public.get(row.get("staffId"))
                        if staff_type == "teacher"
                        else None,
                        employee=employee_by_public.get(row.get("staffId"))
                        if staff_type != "teacher"
                        else None,
                        date=to_date(row.get("date")),
                        status=row.get("status", "present"),
                        entry_time=to_time(row.get("entryTime")),
                    )
                )
            created += len(batch)
            StaffAttendance.objects.bulk_create(batch, ignore_conflicts=True)
        self.stdout.write(f"  staff attendance: {created} rows attempted")

    def seed_results(self, data):
        """Attach the class, batch, pass marks and roster to the seeded exams.

        The exam row already exists from seed_omr, so this only fills in what
        only a result knows. A result with no matching exam is still created, so
        a mock file that lists a result but not its sheet does not silently lose
        the roster.
        """
        ResultEntry.objects.all().delete()
        unit_by_public = {c.public_id: c for c in Unit.objects.all()}
        resolve_batch = batch_resolver(self.batch_public_ids)
        students_by_mock = self.students_by_mock

        raw = data["results.json"]
        rows = raw.get("results", []) if isinstance(raw, dict) else raw

        for row in rows:
            unit = unit_by_public.get(row.get("unitId"))
            if not unit:
                continue
            subject_label = row.get("subject", "")
            exam_name = row.get("examName", "")
            exam_date = to_date(row.get("examDate"))
            status = row.get("status", "draft")
            if status in ("published", "approved", "completed"):
                status = Exam.Status.PUBLISHED
            else:
                status = Exam.Status.ACTIVE

            exam = None
            if exam is None:
                exam = Exam.objects.filter(
                    exam_name=exam_name, exam_date=exam_date
                ).first()
            if exam is None:
                exam = Exam.objects.create(
                    exam_name=exam_name,
                    exam_date=exam_date,
                    status=status,
                )
                if row.get("id"):
                    self.exam_ids_by_mock[row["id"]] = exam.pk

            exam.unit = unit
            exam.batch = resolve_batch(row.get("unitId"), row.get("batchId"))
            exam.status = status
            exam.published_at = to_dt(row.get("publishedAt")) or None
            # The mock names the template by its string id; the exam keeps it as
            # a real foreign key and reads the whole paper off it, so the mock's
            # own marks and layout copies have nowhere to go and are ignored.
            config = dict(row.get("paperConfig") or {})
            mock_template = config.pop("template", None)
            if mock_template:
                exam.template_id = self.template_ids_by_mock.get(mock_template)
            # How many copies of the paper were printed and graded is a fact
            # about this sitting, so unlike the paper itself it stays on the exam.
            exam.total_sets = int(config.get("totalSets") or row.get("totalSets") or 1)
            exam.capture_paper_totals()
            exam.save()

            entries = []
            for entry in row.get("entries", []):
                entries.append(
                    ResultEntry(
                        result=exam,
                        student=students_by_mock.get(entry.get("studentId")),
                        student_name=entry.get("studentName", ""),
                        mcq_marks=num(entry.get("mcqMarks", 0)),
                        written_marks=num(entry.get("writtenMarks", 0)),
                        marks_obtained=num(entry.get("marksObtained", 0)),
                        remarks=entry.get("remarks", ""),
                        subject_marks=entry.get("subjectMarks") or {},
                    )
                )
            ResultEntry.objects.bulk_create(
                [e for e in entries if e.student_id is not None],
                ignore_conflicts=True,
            )

    def seed_omr(self, data):
        # The exams are built before the templates, so an exam gets its paper and
        # its mark totals in seed_results, which runs next and is the pass that
        # knows which template each exam belongs to.
        for row in data["exam.json"].get("omrExams", []):
            raw_status = str(row.get("status", "draft"))
            if raw_status.lower() == "completed":
                status = Exam.Status.COMPLETED
            elif raw_status.lower() == "published":
                status = Exam.Status.PUBLISHED
            elif raw_status.lower() == "active":
                status = Exam.Status.ACTIVE
            else:
                status = Exam.Status.DRAFT
            exam = Exam.objects.create(
                exam_name=row.get("examName", ""),
                exam_date=to_date(row.get("examDate")),
                total_sets=int(row.get("totalSets", 1)),
                status=status,
                answer_keys=row.get("answerKeys", {}),
            )
            if row.get("id"):
                self.exam_ids_by_mock[row["id"]] = exam.pk

        for row in data["omr_templates.json"]:
            template = ExamTemplate.objects.create(
                name=row.get("name", ""),
                omr_set=str(row.get("omrSet", 1)),
                mode=row.get("mode", "mcq"),
            )
            if row.get("id"):
                self.template_ids_by_mock[row["id"]] = template.pk
            subjects = []
            for subj in row.get("subjects", []):
                pass_mode = subj.get("passMode", "separate")
                subjects.append(
                    ExamTemplateSubject(
                        template=template,
                        subject=subj.get("subject", ""),
                        total_questions=int(subj.get("totalQuestions", 0)),
                        per_mcq_marks=num(subj.get("perMcqMarks", 0)),
                        pass_marks=num(subj.get("passMarks", 0)),
                        negative_mark=num(subj.get("negativeMark", 0)),
                        pass_mode=(
                            ExamTemplateSubject.PassMode.COMBINED
                            if pass_mode == "combined"
                            else ExamTemplateSubject.PassMode.SEPARATE
                        ),
                        written_full_marks=num(subj.get("writtenFullMarks", 0)),
                        written_pass_marks=num(subj.get("writtenPassMarks", 0)),
                    )
                )
            ExamTemplateSubject.objects.bulk_create(subjects, ignore_conflicts=True)

    def seed_finance(self, data):
        Payment.objects.all().delete()
        SalaryRecord.objects.all().delete()

        students_by_mock = self.students_by_mock
        method_by_type = {m.type: m for m in PaymentMethod.objects.all()}

        rows = data["payments.json"]
        created = 0
        for chunk in chunked(rows):
            batch = []
            for row in chunk:
                student = students_by_mock.get(row.get("studentId"))
                if not student:
                    continue
                batch.append(
                    Payment(
                        public_id=row.get("id", None),
                        student=student,
                        fee_type=row.get("feeType", "monthly"),
                        amount=num(row.get("amount", 0)),
                        discount=num(row.get("discount", 0)),
                        paid=num(row.get("paid", 0)),
                        due=num(row.get("due", 0)),
                        status=row.get("status", "paid"),
                        payment_method=method_by_type.get(row.get("paymentMethod")),
                        payment_date=to_date(row.get("paymentDate")),
                        collector_name=row.get("collectorName", ""),
                        receipt_number=row.get("receiptNumber", ""),
                        notes=row.get("notes", ""),
                        payment_months=row.get("paymentMonths", []),
                    )
                )
            created += len(batch)
            Payment.objects.bulk_create(batch, ignore_conflicts=True)
        self.stdout.write(f"  payments: {created} rows attempted")

        teacher_by_public = {t.public_id: t for t in Teacher.objects.all()}
        employee_by_public = {e.public_id: e for e in Employee.objects.all()}

        rows = data["salary.json"]
        created = 0
        for chunk in chunked(rows):
            batch = []
            for row in chunk:
                employee = employee_by_public.get(row.get("employeeId"))
                if not employee:
                    continue
                month_str = str(row.get("month", ""))
                try:
                    month = int(month_str.split("-")[1])
                except (IndexError, ValueError):
                    month = 1
                batch.append(
                    SalaryRecord(
                        public_id=row.get("id", None),
                        employee=employee,
                        teacher=teacher_by_public.get(row.get("teacherId")),
                        month=month,
                        year=int(row.get("year", 0)),
                        basic=num(row.get("basic", 0)),
                        allowance=num(row.get("allowance", 0)),
                        deduction=num(row.get("deduction", 0)),
                        bonus=num(row.get("bonus", 0)),
                        gross_salary=num(row.get("grossSalary", 0)),
                        net_salary=num(row.get("netSalary", 0)),
                        status=row.get("status", "pending"),
                        attendance_days=int(row.get("attendanceDays", 0)),
                        present_days=int(row.get("presentDays", 0)),
                        absent_days=int(row.get("absentDays", 0)),
                        late_days=int(row.get("lateDays", 0)),
                        payment_date=to_date(row.get("paymentDate")),
                        notes=row.get("notes", ""),
                    )
                )
            created += len(batch)
            SalaryRecord.objects.bulk_create(batch, ignore_conflicts=True)
        self.stdout.write(f"  salary: {created} rows attempted")

    def recalc_fees(self):
        count = 0
        for student in Student.objects.all():
            student.recalculate_fees()
            count += 1
        self.stdout.write(f"  recalculated fees for {count} students")

    def seed_events(self, data):
        Event.objects.all().delete()
        events = []
        for row in data["events.json"]:
            events.append(
                Event(
                    title=row.get("title", ""),
                    description=row.get("description", ""),
                    event_date=to_date(row.get("eventDate")),
                    publish_date=to_date(row.get("publishDate")),
                    type=row.get("type", "notice"),
                    location=row.get("location", ""),
                    audience=row.get("audience", "all"),
                    status=row.get("status", "published"),
                )
            )
        Event.objects.bulk_create(events, ignore_conflicts=True)

    def seed_sms(self, data):
        SmsBalanceSms.objects.all().delete()
        SmsTemplate.objects.all().delete()
        SmsMessage.objects.all().delete()

        bal = data["sms_balance.json"]
        SmsBalanceSms.objects.create(
            total=int(bal.get("total", 0)),
            used=int(bal.get("used", 0)),
        )

        template_by_public = {}
        for row in data["sms_templates.json"]:
            template = SmsTemplate.objects.create(
                public_id=row.get("id", None),
                name=row.get("name", ""),
                type=row.get("type", "others"),
                body=row.get("body", ""),
                variables=row.get("variables", []),
            )
            template_by_public[template.public_id] = template

        messages = []
        exams_by_pk = {e.pk: e for e in Exam.objects.all()}
        for row in data["sms_messages.json"]:
            # A result message is filed against the exam it is a result of, which
            # is the only thing that tells a result apart from an attendance
            # reminder to the same student. The mock names it by the numeric
            # primary key, matching the results page, and a key that is not an
            # exam leaves the message with none rather than attaching it to the
            # wrong paper.
            exam_id = to_int(row.get("examId"))
            if exam_id is None:
                # Exported fixtures name the exam by its mock id (pks change on
                # every reseed); fall back to the map built while seeding exams.
                exam_id = self.exam_ids_by_mock.get(str(row.get("examId") or ""))
            # The fixture names the recipient the same way it names a student,
            # and the app now addresses them by number instead.
            recipient_ref = str(row.get("recipientId") or "")
            recipient = self.students_by_mock.get(recipient_ref)
            messages.append(
                SmsMessage(
                    template=template_by_public.get(row.get("templateId")),
                    exam=exams_by_pk.get(exam_id) if exam_id else None,
                    template_name=row.get("templateName", ""),
                    template_type=row.get("templateType", ""),
                    recipient_type=row.get("recipientType", ""),
                    recipient_id=str(recipient.pk) if recipient else recipient_ref,
                    recipient_name=row.get("recipientName", ""),
                    phone=row.get("phone", ""),
                    message=row.get("message", ""),
                    status=row.get("status", "sent"),
                    sent_at=to_dt(row.get("sentAt")) or None,
                )
            )
        SmsMessage.objects.bulk_create(messages, ignore_conflicts=True)

        # The per-student mode's template, resolved now that the templates exist.
        # Left unresolved, a seeded `per_student` config would name a template
        # that was never created and every scan would send nothing while the
        # settings page read as configured.
        system_config = data.get("system_config.json") or {}
        if system_config.get("resultSmsMode") == "per_student":
            template = None
            wanted_id = system_config.get("resultSmsTemplateId")
            wanted_name = system_config.get("resultSmsTemplateName")
            if wanted_id:
                template = template_by_public.get(wanted_id)
            if template is None and wanted_name:
                template = SmsTemplate.objects.filter(name=wanted_name, type="result").first()
            if template is None:
                template = SmsTemplate.objects.filter(type="result").first()
            config_row = SystemConfig.objects.first()
            if config_row and template is not None:
                config_row.result_sms_template_id = template.public_id
                config_row.save(update_fields=["result_sms_template_id"])

    def seed_users(self, data):
        User.objects.exclude(is_superuser=True).delete()

        if not User.objects.filter(is_superuser=True).exists():
            User.objects.create_superuser(
                username="superadmin@example.com",
                password="password123",
                name="Super Admin",
            )

        for row in data["coach_admins.json"]:
            email = row.get("email", "")
            if not email:
                continue
            username = email
            user, created = User.objects.get_or_create(
                username=username,
                defaults={
                    "name": row.get("name", "Admin"),
                    "phone": "",
                    "role": User.Role.ADMIN,
                    "status": row.get("status", "active"),
                },
            )
            if created:
                user.set_password(row.get("password", "password123"))
                user.save()
            else:
                user.role = User.Role.ADMIN
                user.name = row.get("name", user.name)
                user.set_password(row.get("password", "password123"))
                user.save()

        teacher_by_public = {t.public_id: t for t in Teacher.objects.all()}
        allowed_roles = {User.Role.TEACHER, User.Role.PARENT, User.Role.ACCOUNTANT}
        for row in data["coaching_users.json"]:
            role = row.get("role", "")
            if role not in allowed_roles:
                continue
            username = row.get("username", "")
            if not username or User.objects.filter(username=username).exists():
                continue
            user = User.objects.create_user(
                username=username,
                password=row.get("password", "teacher123"),
                name=row.get("name", ""),
                role=role,
                phone=row.get("phone", ""),
                status=row.get("status", "active"),
            )
            if role == User.Role.PARENT and row.get("children"):
                children = []
                for child in row["children"]:
                    ref = child.get("id")
                    if not ref:
                        continue
                    student = self.students_by_mock.get(ref)
                    children.append({"id": str(student.pk) if student else ref})
                user.children_refs = children
                user.save()
            elif role == User.Role.TEACHER:
                teacher = teacher_by_public.get(row.get("profileId"))
                if teacher:
                    teacher.user = user
                    teacher.save(update_fields=["user"])

    @transaction.atomic
    def handle(self, *args, **options):
        # Before anything reads or writes, and before the directory check, so a
        # mistyped path on a real database still cannot destroy it.
        self.guard_target_database(options)

        data_dir = self.get_path(options)
        self.stdout.write(f"Seeding from {data_dir}")
        if not os.path.isdir(data_dir):
            self.stderr.write(f"mockData directory not found: {data_dir}")
            return

        if options["clear"]:
            self.clear()

        data = {name: self.load(data_dir, name) for name in os.listdir(data_dir)
                if name.endswith(".json")}

        self.stdout.write("Seeding base config...")
        self.seed_basic(data)
        self.stdout.write("Seeding filter options, units, batches...")
        self.seed_filter_options_and_units(data)
        self.stdout.write("Seeding subjects...")
        self.seed_subjects(data)
        self.stdout.write("Seeding teachers and employees...")
        self.seed_teachers_employees(data)
        self.stdout.write("Seeding students and guardians...")
        self.seed_students(data)
        self.stdout.write("Seeding leaves...")
        self.seed_leaves(data)
        self.stdout.write("Seeding routines...")
        self.seed_routines(data)
        self.stdout.write("Seeding attendance...")
        self.seed_attendance(data)
        self.stdout.write("Seeding OMR data...")
        # The exam rows are built here, so this has to run before the results
        # pass: the results pass fills in the class, batch and pass marks on
        # these same rows rather than creating a second exam of its own.
        self.seed_omr(data)
        self.stdout.write("Seeding results...")
        self.seed_results(data)
        self.stdout.write("Seeding finance...")
        self.seed_finance(data)
        self.stdout.write("Recalculating student fees...")
        self.recalc_fees()
        self.stdout.write("Seeding events...")
        self.seed_events(data)
        self.stdout.write("Seeding SMS data...")
        self.seed_sms(data)
        self.stdout.write("Seeding users...")
        self.seed_users(data)

        self.stdout.write(self.style.SUCCESS("Seed completed."))